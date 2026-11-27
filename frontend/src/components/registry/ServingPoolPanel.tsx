import { useEffect, useRef, useState } from 'react';
import apiClient from '../../api/client';
import type { Deployment } from '../../types/deployment';

type PoolState = {
  active_run: string;
  target_run: string | null;
  phase: string;
  ready_replicas: number;
  expected_replicas: number;
  message: string | null;
  activation_enabled: boolean;
};

export default function ServingPoolPanel({ deployments, refresh }: {
  deployments: Deployment[];
  refresh: () => unknown;
}) {
  const [pool, setPool] = useState<PoolState | null>(null);
  const [deployment, setDeployment] = useState('');
  const [key, setKey] = useState('');
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState('');
  const previousPhase = useRef('');
  const refreshRef = useRef(refresh);
  useEffect(() => { refreshRef.current = refresh; }, [refresh]);
  useEffect(() => {
    let cancelled = false;
    let next: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const { data } = await apiClient.get<PoolState>('/serving-pool');
        if (cancelled) return;
        setPool(data);
        if (previousPhase.current && data.phase !== previousPhase.current) void refreshRef.current();
        previousPhase.current = data.phase;
      } catch {
        if (!cancelled) setPool(null);
      } finally {
        if (!cancelled) next = setTimeout(poll, 4000);
      }
    }
    void poll();
    return () => { cancelled = true; clearTimeout(next); };
  }, []);
  const busy = pool && ['queued', 'activating', 'rolling_back'].includes(pool.phase);
  const eligible = deployments.filter(item => item.can_activate && item.id);

  return <section aria-labelledby="serving-pool-heading" className="rounded border p-4 space-y-3">
    <h2 id="serving-pool-heading" className="font-semibold">Shared serving pool</h2>
    <div aria-live="polite">
      {pool ? <p>Run <code>{pool.active_run}</code> · {pool.phase.replace('_', ' ')} · {pool.ready_replicas}/{pool.expected_replicas} replicas ready
        {pool.target_run && <> · Target <code>{pool.target_run}</code></>}</p> : <p>Serving status unavailable.</p>}
      {pool?.message && <p>{pool.message}</p>}
    </div>
    {pool?.activation_enabled && eligible.length > 0 && <form className="flex flex-wrap items-end gap-3"
      onSubmit={async event => {
        event.preventDefault();
        setWaiting(true);
        setError('');
        try {
          await apiClient.post(`/deployments/${Number(deployment)}/activate`, null,
            { headers: { 'X-Serving-Operator-Key': key } });
          setPool(current => current && { ...current, phase: 'queued', ready_replicas: 0 });
        } catch (e) {
          const failure = e as { response?: { data?: { detail?: unknown } } };
          const detail = failure.response?.data?.detail;
          setError(typeof detail === 'string' ? detail : 'Could not queue model activation.');
        } finally {
          setKey('');
          setWaiting(false);
        }
      }}>
      <label>Owned deployment <select required value={deployment} onChange={event => setDeployment(event.target.value)}>
        <option value="">Select deployment</option>
        {eligible.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
      </select></label>
      <label>Operator key <input required type="password" autoComplete="off" value={key}
        onChange={event => setKey(event.target.value)} /></label>
      <button type="submit" className="rounded border px-3 py-1" disabled={waiting || Boolean(busy)}>Activate model</button>
      <p className="basis-full">Activation temporarily pauses predictions across the shared pool.</p>
    </form>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
