import { useCallback, useEffect, useState } from 'react';
import { getClaimOptions, type ClaimOptions } from '../../services/api';
import type { ClaimState } from './ClaimData';

/**
 * Whether the current user may claim or release this asset, and any request in
 * flight. One read per asset, shared by the header status and the action button.
 */
export function useClaimOptions(assetId: string): ClaimState {
  const [loaded, setLoaded] = useState<{ assetId: string; options: ClaimOptions | null } | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    getClaimOptions(assetId)
      .then((options) => {
        if (!cancelled) setLoaded({ assetId, options });
      })
      .catch(() => {
        if (!cancelled) setLoaded({ assetId, options: null });
      });
    return () => {
      cancelled = true;
    };
  }, [assetId, version]);

  const reload = useCallback(() => setVersion((v) => v + 1), []);
  return { options: loaded?.assetId === assetId ? loaded.options : null, reload };
}
