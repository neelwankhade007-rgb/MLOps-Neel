import { useEffect, useState } from 'react';

type Report = {
  title: string;
  setup: string;
  findings: string;
  limitations: string;
  figures: string[];
  measurements: string;
  tables: { number: number; title: string; labels: string[]; rows: string[][] }[];
};

const strategyNames: Record<string, string> = {
  native: 'Native Kubernetes',
  round_robin: 'Round Robin',
  rr: 'Round Robin',
  weighted_round_robin: 'Weighted Round Robin',
  wrr: 'Weighted Round Robin',
  adaptive: 'Adaptive',
};
const strategyName = (strategy: string) => strategyNames[strategy.toLowerCase()] ?? strategy.replaceAll('_', ' ');

async function loadReport(signal: AbortSignal): Promise<Report> {
  async function read(path: string) {
    const response = await fetch(path, { signal });
    if (!response.ok) throw new Error('Report bundle unavailable');
    return response.json();
  }

  const manifest = await read('/chapter5/report.json');
  if (manifest.version !== 1 || manifest.qualification !== 'qualified' ||
      typeof manifest.measurements !== 'string' || !/^(?:[a-z0-9-]+\/)?$/.test(manifest.measurements) ||
      !Array.isArray(manifest.tables) || manifest.tables.length !== 4 ||
      !Array.isArray(manifest.figures) || manifest.figures.length !== 4) {
    throw new Error('A qualified Chapter 5 report is required');
  }
  const measurements = await read(`/chapter5/${manifest.measurements}tables.json`);
  const tables = manifest.tables.map((table: Omit<Report['tables'][number], 'rows'>) => {
    const rows = measurements[table.number];
    if (!Array.isArray(rows) || rows.length < 2 ||
        rows.some(row => !Array.isArray(row) || row.length !== 1 + table.labels.length * 3 ||
          row.some(value => typeof value !== 'string')) ||
        rows[0].slice(1).some((key: string, index: number) => !key.endsWith(['_mean', '_sd', '_n'][index % 3])) ||
        rows.slice(1).some(row => row.slice(1).some((value: string) => value !== '' && !Number.isFinite(Number(value))))) {
      throw new Error('Invalid Chapter 5 table');
    }
    return { ...table, rows };
  });
  return {
    ...manifest,
    tables,
    figures: manifest.figures,
  };
}

export default function ExperimentalResultsPage() {
  const [report, setReport] = useState<Report | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    void loadReport(controller.signal).then(setReport).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, []);

  return <section className="min-w-0 space-y-5 text-[var(--text-primary)]">
    <h1 className="text-2xl font-bold">Experimental results</h1>
    {!report ? <p role="status" className="rounded-xl border border-[var(--surface-border)] bg-[var(--surface-card)] p-5">
      {failed ? 'The qualified report is unavailable.' : 'Loading the qualified report?'}
    </p> : <>
      <section className="rounded-xl border border-[var(--surface-border)] bg-[var(--surface-card)] p-4">
        <h2 className="font-semibold">{report.title}</h2>
        <p className="mt-1 text-sm text-[var(--text-secondary)]">{report.setup}</p>
      </section>
      <p className="text-xs text-[var(--text-secondary)]">Tables show mean ? sample SD (n). A dash marks an unavailable value.</p>
      {report.tables.map(({ number, title, labels, rows: [header, ...rows] }) => {
        const means = header.map((key, i) => key.endsWith('_mean') ? i : -1).filter(i => i >= 0);
        return <div key={number} className="overflow-x-auto rounded-xl border border-[var(--surface-border)] bg-[var(--surface-card)]">
          <table className="w-full text-xs sm:text-sm">
            <caption className="bg-[var(--surface-muted)] p-3 text-left font-semibold">Table 5.{number} · {title} · Mean ± sample SD (n)</caption>
            <thead><tr><th scope="col" className="p-3 text-left">Strategy</th>{means.map(i => <th scope="col" className="px-3 py-2 text-right" key={i}>{labels[(i - 1) / 3]}</th>)}</tr></thead>
            <tbody>{rows.map(row => <tr className="border-t border-[var(--surface-border)]" key={row[0]}>
              <th scope="row" className="px-3 py-1.5 text-left">{strategyName(row[0])}</th>
              {means.map(i => <td className="whitespace-nowrap px-3 py-1.5 text-right tabular-nums" key={i}>{row[i] ? `${Number(row[i]).toFixed(3)} ± ${row[i + 1] ? Number(row[i + 1]).toFixed(3) : '—'} (${row[i + 2]})` : '—'}</td>)}
            </tr>)}</tbody>
          </table>
        </div>;
      })}

      <div className="grid gap-4 lg:grid-cols-2">{report.figures.map((title, index) => (
        <figure key={title} className="overflow-hidden rounded-xl border border-[var(--surface-border)] bg-[var(--surface-card)]">
          <img className="w-full" src={`/chapter5/${report.measurements}figure-5.${index + 1}.svg`} loading="lazy" alt={title} />
          <figcaption className="p-3 text-sm">Figure 5.{index + 1} ? {title}</figcaption>
        </figure>
      ))}</div>
      <section className="space-y-3 rounded-xl border border-[var(--surface-border)] bg-[var(--surface-card)] p-4 text-sm">
        <div><h2 className="font-semibold">Findings</h2><p className="text-[var(--text-secondary)]">{report.findings}</p></div>
        <div><h2 className="font-semibold">Experimental limitations</h2><p className="text-[var(--text-secondary)]">{report.limitations}</p></div>
      </section>
    </>}
  </section>;
}
