import { createContext, useContext } from 'react';
import type { ToastMessage } from '../../rbac/ui';
import type { DomainTag, KeyInfo, MetadataConfig, WhoAmI } from '../../../types/metadata';

export interface MetadataContextValue {
  whoami: WhoAmI;
  config: MetadataConfig;
  isAdmin: boolean;
  /** The caller sees only the objects it owns, not every catalog. */
  ownedOnly: boolean;
  /** Tag keys in use or governed, for autocomplete. */
  keys: KeyInfo[];
  /** Discover domain and subdomain tags by lowercased key (Discover matches them in any case). */
  domains: Record<string, DomainTag>;
  /** Bumped after anything is saved so lists reload. */
  refreshToken: number;
  bumpRefresh: () => void;
  openObject: (name: string, column?: string | null) => void;
  openChangeSet: (id: string) => void;
  openRun: (id: string) => void;
  notify: (text: string, opts?: Pick<ToastMessage, 'link' | 'kind'>) => void;
}

export const MetadataContext = createContext<MetadataContextValue | null>(null);

export function useMetadata(): MetadataContextValue {
  const ctx = useContext(MetadataContext);
  if (!ctx) throw new Error('useMetadata must be used inside the Metadata Manager');
  return ctx;
}

/** The Discover domain or subdomain a tag key puts objects in, if any. Safe outside the Metadata Manager. */
export function useDomainTag(key: string): DomainTag | undefined {
  return useContext(MetadataContext)?.domains[key.trim().toLowerCase()];
}
