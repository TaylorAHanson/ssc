import { useMemo } from 'react';
import { ArrowDown, ArrowUp, EyeOff, Plus, RotateCcw, Trash2 } from 'lucide-react';
import { Button } from '../../components/ui/button';
import type { NavLayout, NavLayoutSection, SettingField } from '../../services/api';
import { useBrandingStore } from '../../stores/brandingStore';

const inputCls =
  'w-full px-2.5 py-1.5 border rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-primary/20 border-gray-200';
const iconBtn =
  'p-1.5 rounded text-gray-400 hover:text-gray-700 hover:bg-gray-100 disabled:opacity-30 disabled:hover:bg-transparent disabled:cursor-not-allowed';

// Layout entry marking where a section's embedded apps appear (see Sidebar.tsx).
const EMBEDDED_APPS = 'embedded_apps';

function swap<T>(arr: T[], a: number, b: number): T[] {
  const next = arr.slice();
  [next[a], next[b]] = [next[b], next[a]];
  return next;
}

/**
 * Editor for the sidebar layout (the `navigation` catalog setting): rename and
 * reorder sections, add or remove them, and rename, reorder or move pages
 * between them. Pages can't be added or removed here; showing or hiding one is
 * done in Features & Navigation, so a hidden page is only flagged.
 */
export function NavigationEditor({
  field,
  value,
  onChange,
}: {
  field: SettingField;
  value: NavLayout;
  onChange: (value: NavLayout) => void;
}) {
  const uiTabs = useBrandingStore((s) => s.uiTabs);
  const defaults = useMemo<NavLayout>(
    () => (field.default as NavLayout | undefined) ?? { sections: [] },
    [field.default],
  );
  const defaultTitles = useMemo(() => new Map(defaults.sections.map((s) => [s.id, s.title])), [defaults]);
  const defaultLabels = useMemo(
    () => new Map(defaults.sections.flatMap((s) => s.items.map((i) => [i.id, i.label] as const))),
    [defaults],
  );

  const sections = value?.sections ?? [];
  const isDefault = JSON.stringify(sections) === JSON.stringify(defaults.sections);
  const set = (next: NavLayoutSection[]) => onChange({ sections: next });
  const updateSection = (idx: number, patch: Partial<NavLayoutSection>) =>
    set(sections.map((s, i) => (i === idx ? { ...s, ...patch } : s)));

  const addSection = () => {
    const ids = new Set(sections.map((s) => s.id));
    let n = 1;
    while (ids.has(`custom_${n}`)) n += 1;
    set([...sections, { id: `custom_${n}`, title: 'New section', items: [] }]);
  };

  const moveItemTo = (from: number, itemIdx: number, toId: string) => {
    const to = sections.findIndex((s) => s.id === toId);
    if (to < 0 || to === from) return;
    const item = sections[from].items[itemIdx];
    set(
      sections.map((s, i) => {
        if (i === from) return { ...s, items: s.items.filter((_, j) => j !== itemIdx) };
        if (i === to) return { ...s, items: [...s.items, item] };
        return s;
      }),
    );
  };

  return (
    <div className="space-y-4 pb-4">
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <label className="text-sm font-medium text-gray-800">{field.label}</label>
          {field.help && <p className="text-xs text-gray-500 max-w-2xl leading-relaxed">{field.help}</p>}
          <p className="text-xs text-gray-500 max-w-2xl leading-relaxed">
            Embedded apps go in the section their sidebar section names (Links &amp; Embedded Apps): where the
            Embedded apps row is, or at the end of any other section. An app that names no section gets one of
            its own.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => onChange(JSON.parse(JSON.stringify(defaults)) as NavLayout)}
          disabled={isDefault}
          title="Put every section and page back where it started, with its original name"
        >
          <RotateCcw className="w-4 h-4 mr-1" /> Reset to default
        </Button>
      </div>

      {sections.map((section, sIdx) => {
        const defaultTitle = defaultTitles.get(section.id);
        return (
          <div key={section.id} className="rounded-md border border-gray-200">
            <div className="flex items-center gap-2 bg-gray-50 px-3 py-2 border-b border-gray-200 rounded-t-md">
              <div className="flex-1 min-w-0">
                <input
                  className={`${inputCls} font-semibold bg-white`}
                  value={section.title}
                  placeholder={defaultTitle || 'Section name'}
                  aria-label="Section name"
                  onChange={(e) => updateSection(sIdx, { title: e.target.value })}
                />
                {defaultTitle && section.title.trim() !== defaultTitle && (
                  <p className="text-[11px] text-gray-400 mt-1">Originally {defaultTitle}</p>
                )}
              </div>
              <button
                type="button"
                className={iconBtn}
                disabled={sIdx === 0}
                onClick={() => set(swap(sections, sIdx, sIdx - 1))}
                title="Move section up"
                aria-label="Move section up"
              >
                <ArrowUp className="w-4 h-4" />
              </button>
              <button
                type="button"
                className={iconBtn}
                disabled={sIdx === sections.length - 1}
                onClick={() => set(swap(sections, sIdx, sIdx + 1))}
                title="Move section down"
                aria-label="Move section down"
              >
                <ArrowDown className="w-4 h-4" />
              </button>
              <button
                type="button"
                className={iconBtn}
                disabled={section.items.length > 0}
                onClick={() => set(sections.filter((_, i) => i !== sIdx))}
                title={section.items.length > 0 ? 'Move its pages to another section first' : 'Remove section'}
                aria-label="Remove section"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>

            {section.items.length === 0 ? (
              <p className="px-3 py-3 text-sm text-gray-400 italic">
                No pages. An empty section isn't shown in the sidebar.
              </p>
            ) : (
              <ul className="divide-y divide-gray-100">
                {section.items.map((item, iIdx) => {
                  const defaultLabel = defaultLabels.get(item.id) || item.id;
                  const hidden = uiTabs?.[item.id] === false;
                  return (
                    <li key={item.id} className="flex items-center gap-2 px-3 py-2">
                      {item.id === EMBEDDED_APPS ? (
                        // A placeholder, not a page: it has no name of its own.
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium text-gray-700 italic">{defaultLabel}</p>
                          <p className="text-[11px] text-gray-400 mt-0.5">
                            Apps from Links &amp; Embedded Apps whose sidebar section is this one appear here.
                          </p>
                        </div>
                      ) : (
                        <div className="flex-1 min-w-0">
                          <input
                            className={inputCls}
                            value={item.label}
                            placeholder={defaultLabel}
                            aria-label={`Label for ${defaultLabel}`}
                            onChange={(e) =>
                              updateSection(sIdx, {
                                items: section.items.map((it, j) => (j === iIdx ? { ...it, label: e.target.value } : it)),
                              })
                            }
                          />
                          <div className="flex items-center gap-2 mt-1 text-[11px] text-gray-400">
                            {item.label.trim() !== defaultLabel && <span>Originally {defaultLabel}</span>}
                            {hidden && (
                              <span className="inline-flex items-center gap-1 text-gray-500">
                                <EyeOff className="w-3 h-3" /> Hidden in Features &amp; Navigation
                              </span>
                            )}
                          </div>
                        </div>
                      )}
                      <select
                        className="w-44 px-2 py-1.5 border rounded-md text-sm bg-white focus:outline-none focus:ring-2 focus:ring-primary/20 border-gray-200"
                        value={section.id}
                        aria-label={`Section for ${defaultLabel}`}
                        onChange={(e) => moveItemTo(sIdx, iIdx, e.target.value)}
                      >
                        {sections.map((s) => (
                          <option key={s.id} value={s.id}>
                            {s.title.trim() || defaultTitles.get(s.id) || 'Untitled section'}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className={iconBtn}
                        disabled={iIdx === 0}
                        onClick={() => updateSection(sIdx, { items: swap(section.items, iIdx, iIdx - 1) })}
                        title="Move up"
                        aria-label={`Move ${defaultLabel} up`}
                      >
                        <ArrowUp className="w-4 h-4" />
                      </button>
                      <button
                        type="button"
                        className={iconBtn}
                        disabled={iIdx === section.items.length - 1}
                        onClick={() => updateSection(sIdx, { items: swap(section.items, iIdx, iIdx + 1) })}
                        title="Move down"
                        aria-label={`Move ${defaultLabel} down`}
                      >
                        <ArrowDown className="w-4 h-4" />
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        );
      })}

      <Button variant="outline" size="sm" onClick={addSection}>
        <Plus className="w-4 h-4 mr-1" /> Add section
      </Button>
    </div>
  );
}
