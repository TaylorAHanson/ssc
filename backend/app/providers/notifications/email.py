from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List
import logging
import re
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import parseaddr

logger = logging.getLogger(__name__)


def split_recipients(to: Optional[str]) -> List[str]:
    """``"a@x.com, b@x.com; Team <c@x.com>"`` -> ``["a@x.com", "b@x.com", "c@x.com"]``.

    Recipient settings are documented as comma-separated; semicolons (Outlook's
    separator) work too. Blanks and repeats (case-insensitive) are dropped.
    """
    out: List[str] = []
    seen = set()
    for part in re.split(r"[,;\n]", to or ""):
        addr = parseaddr(part.strip())[1].strip() if part.strip() else ""
        # "Doe, Jane <j@x.com>" splits into "Doe" (no address, dropped) and "Jane <j@x.com>".
        if "@" in addr and addr.lower() not in seen:
            seen.add(addr.lower())
            out.append(addr)
    return out

class BaseEmailProvider(ABC):
    """Base interface for email providers."""
    
    @abstractmethod
    async def send_email(self, to: str, subject: str, body: str, html_body: str, from_email: Optional[str] = None) -> bool:
        """Send an email."""
        pass


class MockEmailProvider(BaseEmailProvider):
    """Mock email provider that just logs the email."""
    
    async def send_email(self, to: str, subject: str, body: str, html_body: str, from_email: Optional[str] = None) -> bool:
        mock_msg = (
            f"\n======== MOCK EMAIL NOTIFICATION ========\n"
            f"From: {from_email}\n"
            f"To: {to}\n"
            f"Subject: {subject}\n"
            f"Body (Text length): {len(body)}\n"
            f"Body (HTML length): {len(html_body)}\n"
            f"=========================================\n"
        )
        logger.info(mock_msg)
        print(mock_msg)
        return True


class SMTPEmailProvider(BaseEmailProvider):
    """Email provider using SMTP."""
    
    def __init__(self, host: str, port: int, user: str = "", password: str = ""):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        
    async def send_email(self, to: str, subject: str, body: str, html_body: str, from_email: Optional[str] = None) -> bool:
        import smtplib
        
        recipients = split_recipients(to)
        if not recipients:
            raise ValueError(f"No valid recipient address in {to!r}")
        msg = MIMEMultipart("alternative")
        msg['From'] = from_email or self.user or "noreply@databricks.com"
        msg['To'] = ", ".join(recipients)
        msg['Subject'] = subject
        
        part1 = MIMEText(body, 'plain')
        part2 = MIMEText(html_body, 'html')
        msg.attach(part1)
        msg.attach(part2)
        
        # Using synchronous smtplib in async function
        # In a high-throughput scenario, this should be run in an executor
        with smtplib.SMTP(self.host, self.port) as server:
            if self.port == 587:
                server.starttls()
            
            if self.user and self.password:
                server.login(self.user, self.password)
            
            server.send_message(msg, to_addrs=recipients)
            
        return True


class SESEmailProvider(BaseEmailProvider):
    """Email provider using AWS SES, sent in-process via boto3.

    Authentication uses static IAM credentials (access key id + secret access
    key, optionally a session token) read from a Databricks secret scope. This
    deliberately avoids ``dbutils.credentials.getServiceCredentialsProvider``,
    which is not available from a serverless Databricks App. If no IAM
    credentials are configured, boto3 falls back to the ambient credential
    chain (env vars, instance profile, etc.).
    """

    def __init__(self, region: str):
        self.region = region

    def _send_sync(self, to: str, subject: str, body: str, html_body: str, from_email: str) -> str:
        """Synchronous boto3 SES send. Runs in a thread via send_email()."""
        import boto3
        from app.core.config import settings

        recipients = split_recipients(to)
        if not recipients:
            raise ValueError(f"No valid recipient address in {to!r}")
        msg = MIMEMultipart("alternative")
        msg["From"] = from_email
        msg["To"] = ", ".join(recipients)
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        # IAM credentials from a Databricks secret. Returns None to let boto3
        # use its default credential resolution chain.
        creds = settings.get_ses_aws_credentials() or {}
        if not creds:
            logger.warning(
                "No SES IAM credentials resolved from Databricks secrets "
                "(scope=%s); boto3 will use the ambient AWS credential chain. On a "
                "serverless Databricks App this usually yields 'Unable to locate "
                "credentials' — set NOTIFICATION_EMAIL_SES_SECRET_SCOPE and the "
                "access/secret key names to a scope the app SP can READ.",
                settings.NOTIFICATION_EMAIL_SES_SECRET_SCOPE or "<unset>",
            )

        session = boto3.Session(region_name=self.region, **creds)
        client = session.client("ses")

        response = client.send_raw_email(
            Source=from_email,
            # One entry per address: SES refuses a comma-separated string as a single destination.
            Destinations=recipients,
            RawMessage={"Data": msg.as_string()},
        )
        return response.get("MessageId", "")

    async def send_email(self, to: str, subject: str, body: str, html_body: str, from_email: Optional[str] = None) -> bool:
        import asyncio

        sender = from_email or "noreply@databricks.com"
        try:
            message_id = await asyncio.to_thread(
                self._send_sync, to, subject, body, html_body, sender
            )
            logger.info(f"SES email sent to {to}. MessageId: {message_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to send SES email to {to}: {e}")
            return False
