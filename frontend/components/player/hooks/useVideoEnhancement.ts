import { useEffect, useRef, useState } from 'react';
import { parseStoredBoolean, useLocalStorageState } from '@/lib/hooks/useLocalStorageState';
import type { EnhancementController, EnhancementStatus } from '@/lib/upscaling/controller';

const OFF: EnhancementStatus = { state: 'off', message: 'Off' };

export function useVideoEnhancement(video: HTMLVideoElement | null, source: string, suspended = false) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [enabled, setEnabled] = useLocalStorageState('w2g-player-upscaling-beta', false, parseStoredBoolean);
  const [status, setStatus] = useState<EnhancementStatus>(OFF);
  useEffect(() => {
    if (!video || !hostRef.current || !enabled || suspended) return;
    const host = hostRef.current;
    let cancelled = false;
    let controller: EnhancementController | undefined;
    // No enhancement bundle, workers, models or capability probes until opt-in.
    void import('@/lib/upscaling/controller').then(({ EnhancementController }) => {
      if (!cancelled) controller = new EnhancementController(video, host, setStatus);
    }).catch(() => {
      if (!cancelled) setStatus({ state: 'unavailable', message: 'Enhancement could not load; original playback continues' });
    });
    return () => { cancelled = true; controller?.dispose(); };
  }, [video, source, enabled, suspended]);
  return { hostRef, enabled, setEnabled, status: !enabled ? OFF : suspended ? { state: 'idle' as const, message: 'Paused while motion smoothing adds frames' } : status };
}
