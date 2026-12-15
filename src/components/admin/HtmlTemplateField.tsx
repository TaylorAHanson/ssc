import { useMemo, useRef, useState } from 'react';
import { Eye, EyeOff, RotateCcw } from 'lucide-react';

import { Button } from '../ui/button';
import { useBrandingStore } from '../../stores/brandingStore';
import { renderEmailTemplate } from '../../lib/emailTemplate';

/**
 * An HTML email template setting: a code editor, the tokens it can use (click one
 * to insert it), a preview with example values, and Reset to default.
 *
 * The preview renders in a sandboxed iframe with scripts disabled, so whatever
 * an admin types can't run in the app.
 */
export function HtmlTemplateField({
    value,
    onChange,
    defaultValue,
    previewValues,
}: {
    value: string;
    onChange: (value: string) => void;
    defaultValue?: string;
    previewValues?: Record<string, string>;
}) {
    const brandName = useBrandingStore((s) => s.brandName);
    const [showPreview, setShowPreview] = useState(false);
    const editorRef = useRef<HTMLTextAreaElement | null>(null);
    const tokens = Object.keys(previewValues ?? {});
    // A saved blank falls back to the built-in template, so preview what will be sent.
    const effective = value.trim() ? value : (defaultValue ?? '');

    const previewHtml = useMemo(() => {
        const values = { ...(previewValues ?? {}) };
        if ('brand_name' in values && brandName) values.brand_name = brandName;
        return (
            '<!doctype html><html><head><meta charset="utf-8"><style>' +
            'body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;' +
            'color:#374151;font-size:14px;line-height:1.6;margin:16px;}</style></head><body>' +
            renderEmailTemplate(effective, values) +
            '</body></html>'
        );
    }, [effective, previewValues, brandName]);

    const insertToken = (token: string) => {
        const text = `{{${token}}}`;
        const el = editorRef.current;
        const start = el?.selectionStart ?? value.length;
        const end = el?.selectionEnd ?? value.length;
        onChange(value.slice(0, start) + text + value.slice(end));
        window.requestAnimationFrame(() => {
            el?.focus();
            el?.setSelectionRange(start + text.length, start + text.length);
        });
    };

    return (
        <div className="space-y-2">
            {tokens.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-gray-500 mr-1">Insert:</span>
                    {tokens.map((token) => (
                        <button
                            key={token}
                            type="button"
                            onClick={() => insertToken(token)}
                            className="px-1.5 py-0.5 rounded border border-gray-200 bg-gray-50 hover:bg-gray-100 text-[11px] font-mono text-gray-700"
                        >
                            {`{{${token}}}`}
                        </button>
                    ))}
                </div>
            )}
            <textarea
                ref={editorRef}
                value={value}
                onChange={(e) => onChange(e.target.value)}
                rows={14}
                spellCheck={false}
                placeholder={defaultValue ? 'Blank: the built-in template is sent.' : undefined}
                className="w-full px-3 py-2 border rounded-md text-xs font-mono leading-relaxed resize-y focus:outline-none focus:ring-2 focus:ring-primary/20 border-gray-200"
            />
            <div className="flex items-center gap-2">
                <Button type="button" variant="outline" size="sm" onClick={() => setShowPreview((v) => !v)}>
                    {showPreview ? <EyeOff className="w-4 h-4 mr-1" /> : <Eye className="w-4 h-4 mr-1" />}
                    {showPreview ? 'Hide preview' : 'Preview'}
                </Button>
                {defaultValue !== undefined && value !== defaultValue && (
                    <Button type="button" variant="outline" size="sm" onClick={() => onChange(defaultValue)}>
                        <RotateCcw className="w-4 h-4 mr-1" />
                        Reset to default
                    </Button>
                )}
            </div>
            {showPreview && (
                <div className="space-y-1">
                    <p className="text-xs text-gray-500">
                        With example values. The real email also carries the branded header and footer.
                    </p>
                    <iframe
                        title="Email preview"
                        sandbox=""
                        srcDoc={previewHtml}
                        className="w-full h-96 rounded-md border border-gray-200 bg-white"
                    />
                </div>
            )}
        </div>
    );
}
