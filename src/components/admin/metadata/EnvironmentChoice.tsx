import { EnvBadge } from './badges';
import { useMetadata } from './context';
import { blockedReason, settleTicks, topEnvironment } from './envOrder';

export interface EnvironmentChoiceProps {
  value: string[];
  onChange: (environments: string[]) => void;
  /** Environments the changed objects are already in; not offered as copies. */
  exclude?: string[];
  /** Environments the changed objects are in, for the one-at-a-time rule (defaults to `exclude`). */
  sources?: string[];
  disabled?: boolean;
}

/** "Also make these changes in": copies every change to the same object in the ticked environments. */
export function EnvironmentChoice({ value, onChange, exclude = [], sources, disabled }: EnvironmentChoiceProps) {
  const { config } = useMetadata();
  const from = sources ?? exclude;
  const options = config.environments.filter((env) => !exclude.includes(env.key));
  if (config.environments.length < 2 || !options.length) return null;
  const top = topEnvironment(config);
  const fromTop = !!top && from.length > 0 && from.every((s) => s === top);
  return (
    <fieldset className="space-y-1 rounded-md border border-gray-200 px-3 py-2" disabled={disabled}>
      <legend className="px-1 text-sm font-medium text-gray-900">Also make these changes in</legend>
      <p className="text-xs text-gray-500">
        Copies each change to the same object in every environment you tick, for example from <code>sales_dev</code> to <code>sales_prd</code>. Objects
        with no counterpart there are only changed where they are.
        {fromTop && config.push_down_default !== false && ' Production changes are copied to the lower environments unless you untick them.'}
        {config.promote_in_order !== false && !fromTop && ' Changes move up one environment at a time.'}
      </p>
      <div className="flex flex-wrap gap-4">
        {options.map((env) => {
          const blocked = value.includes(env.key) ? null : blockedReason(config, from, value, env.key);
          return (
            <label
              key={env.key}
              title={blocked ?? undefined}
              className={`inline-flex items-center gap-1.5 text-sm ${blocked ? 'cursor-not-allowed opacity-50' : 'cursor-pointer'}`}
            >
              <input
                type="checkbox"
                checked={value.includes(env.key)}
                disabled={!!blocked}
                onChange={(e) =>
                  onChange(settleTicks(config, from, e.target.checked ? [...value, env.key] : value.filter((k) => k !== env.key)))
                }
                className="h-3.5 w-3.5 rounded border-gray-300 text-primary focus:ring-primary"
              />
              <EnvBadge env={env.key} />
              {env.approval === 'all' && <span className="text-xs text-gray-500">(every change needs approval)</span>}
              {blocked && <span className="sr-only">{blocked}</span>}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
