/**
 * The chat link in an OmniGuard owner notice: `/?omniguard_notice=<uuid>`.
 *
 * The link names only the notice (the enforcement audit row's id). The question
 * is built here from a fixed sentence, so a crafted link can't make the user
 * "say" anything else; a value that isn't a UUID is ignored. The backend param
 * name lives in `backend/app/services/omniguard_notice.py` (CHAT_NOTICE_PARAM),
 * and the eval suite `policy_violations.yaml` replays this exact wording, which
 * `test_omniguard_notice.py` checks.
 */
export const OMNIGUARD_NOTICE_PARAM = 'omniguard_notice';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The opening question for a notice, or null when the reference isn't a UUID. */
export function omniguardNoticeQuestion(notice: string | null | undefined): string | null {
    const ref = (notice ?? '').trim();
    if (!UUID_RE.test(ref)) return null;
    return `I got an OmniGuard notice (reference ${ref.toLowerCase()}). Why did this happen, and what can I do about it?`;
}
