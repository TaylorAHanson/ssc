/** The `run_sql` tool's result, as rendered by `SqlResultPanel`. */

export interface SqlResult {
    ok?: boolean;
    columns?: string[];
    rows?: unknown[][];
    row_count?: number;
    truncated?: boolean;
    sql?: string;
}

/** The run_sql payload, when `value` is one (anything else renders nothing). */
export function asSqlResult(value: unknown): SqlResult | null {
    if (!value || typeof value !== 'object') return null;
    const r = value as SqlResult;
    return r.ok === true && typeof r.sql === 'string' ? r : null;
}
