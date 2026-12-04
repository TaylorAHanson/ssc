/**
 * The rows a `run_sql` call returned, as a compact scrollable table.
 *
 * Rendered once per turn, under the final answer (see `ChatView`), not under
 * the tool pill: showing the rows while the agent was still working, then the
 * answer repeating them, read as the same data twice and pulled the page.
 *
 * There is deliberately no "how this was answered" provenance here: data
 * questions are sent to Genie One, which owns that trust story.
 */
import type { SqlResult } from './sqlResult';

const PREVIEW_ROWS = 10;

function cell(value: unknown): string {
    if (value === null || value === undefined) return '—';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
}

export function SqlResultPanel({ result }: { result: SqlResult }) {
    const columns = result.columns ?? [];
    const rows = result.rows ?? [];
    const total = result.row_count ?? rows.length;
    // A single value reads fine in the answer text; a 1x1 table adds nothing.
    if (rows.length === 0 || (rows.length <= 1 && columns.length <= 1)) return null;

    return (
        <div className="mt-2 w-full max-w-[80%] min-w-0">
            <div className="rounded-md border border-gray-200 overflow-auto max-h-72">
                <table className="min-w-full text-[11px]">
                    <thead className="bg-gray-50 sticky top-0">
                        <tr>
                            {columns.map((c) => (
                                <th key={c} className="px-2 py-1 text-left font-semibold text-gray-600 whitespace-nowrap">
                                    {c}
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {rows.slice(0, PREVIEW_ROWS).map((row, i) => (
                            <tr key={i} className="border-t border-gray-100">
                                {row.map((v, j) => (
                                    <td key={j} className="px-2 py-1 text-gray-800 whitespace-nowrap">
                                        {cell(v)}
                                    </td>
                                ))}
                            </tr>
                        ))}
                    </tbody>
                </table>
                {(total > PREVIEW_ROWS || result.truncated) && (
                    <div className="px-2 py-1 text-[10px] text-gray-500 bg-gray-50 border-t border-gray-100">
                        Showing {Math.min(PREVIEW_ROWS, rows.length)} of {total.toLocaleString()}
                        {result.truncated ? '+' : ''} rows.
                    </div>
                )}
            </div>
        </div>
    );
}
