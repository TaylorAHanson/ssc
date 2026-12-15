const SECTION_RE = /\{\{#(\w+)\}\}([\s\S]*?)\{\{\/\1\}\}/g;

/**
 * Fill `{{token}}` placeholders and resolve `{{#token}}...{{/token}}` sections,
 * the same way the backend renders the email (`render_template` in
 * `backend/app/services/omniguard_notice.py`). Preview only.
 */
export function renderEmailTemplate(template: string, values: Record<string, string>): string {
    let out = template.replace(SECTION_RE, (_m, name: string, body: string) =>
        (values[name] ?? '').trim() ? body : '',
    );
    for (const [key, value] of Object.entries(values)) {
        out = out.split(`{{${key}}}`).join(value);
    }
    return out;
}
