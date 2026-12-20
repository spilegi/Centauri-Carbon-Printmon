import { useEffect, useMemo, useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { Skeleton } from '../components/Skeleton';
import { StatCard } from '../components/StatCard';
import { Table } from '../components/Table';
import { categoryLabel } from '../categories';
import { fmtDuration, fmtPct01 } from '../format';
import type { Job, StatsOverview } from '../types';

const TREND_JOB_LIMIT = 1000;

function weekKey(tsS: number): string {
  const d = new Date(tsS * 1000);
  const day = (d.getDay() + 6) % 7; // Monday = 0
  d.setDate(d.getDate() - day);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function buildTrend(jobs: Job[]): { week: string; jobs: number; success: number }[] {
  const map = new Map<string, { jobs: number; success: number }>();
  for (const j of jobs) {
    const k = weekKey(j.startedAt);
    const entry = map.get(k) ?? { jobs: 0, success: 0 };
    entry.jobs += 1;
    if (j.status === 'completed') entry.success += 1;
    map.set(k, entry);
  }
  return [...map.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .slice(-26)
    .map(([week, v]) => ({ week, ...v }));
}

export function StatsPage() {
  const [overview, setOverview] = useState<StatsOverview | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.allSettled([api.statsOverview(), api.listJobs({ limit: TREND_JOB_LIMIT })]).then(([ov, jb]) => {
      if (cancelled) return;
      if (ov.status === 'fulfilled') setOverview(ov.value);
      if (jb.status === 'fulfilled') setJobs(jb.value);
      const firstErr = ov.status === 'rejected' ? ov.reason : jb.status === 'rejected' ? jb.reason : null;
      setError(firstErr ? (firstErr instanceof ApiError ? firstErr.message : 'Failed to load stats') : null);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const trend = useMemo(() => buildTrend(jobs), [jobs]);

  if (error && !overview) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>Statistics</h1>
        </div>
        <div className="form-error">{error}</div>
      </div>
    );
  }

  if (!overview) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>Statistics</h1>
        </div>
        <div className="stat-grid">
          <Skeleton style={{ height: 90 }} />
          <Skeleton style={{ height: 90 }} />
          <Skeleton style={{ height: 90 }} />
          <Skeleton style={{ height: 90 }} />
        </div>
        <Skeleton style={{ height: 260, marginTop: 16 }} />
      </div>
    );
  }

  const failureRate = overview.jobs.total > 0 ? overview.jobs.failed / overview.jobs.total : 0;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Statistics</h1>
      </div>

      <div className="stat-grid">
        <StatCard label="Success rate" value={fmtPct01(overview.successRate)} tone="ok" sub={`${overview.jobs.completed} completed jobs`} />
        <StatCard label="Failure rate" value={fmtPct01(failureRate)} tone={failureRate > 0.2 ? 'err' : 'muted'} sub={`${overview.jobs.failed} failed`} />
        <StatCard label="Total print hours" value={overview.totalPrintHours.toFixed(1)} sub="all time" />
        <StatCard label="Avg duration" value={fmtDuration(overview.avgDurationS)} sub="per job" />
        <StatCard
          label="Filament saved"
          value={`${overview.filamentSavedM.value.toFixed(1)} m`}
          sub={<Badge tone={overview.filamentSavedM.estimated ? 'muted' : 'ok'}>{overview.filamentSavedM.estimated ? 'estimated' : 'measured'}</Badge>}
        />
        <StatCard
          label="Time saved"
          value={fmtDuration(overview.timeSavedS.value)}
          sub={<Badge tone={overview.timeSavedS.estimated ? 'muted' : 'ok'}>{overview.timeSavedS.estimated ? 'estimated' : 'measured'}</Badge>}
        />
      </div>

      <div className="charts-grid">
        <Card title="Failures by category">
          {overview.failureByCategory.length === 0 ? (
            <EmptyState title="No failures recorded" hint="Category breakdown appears once failures are detected." />
          ) : (
            <div className="chart-box">
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={overview.failureByCategory.map((f) => ({ name: categoryLabel(f.category), count: f.count }))}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-20} textAnchor="end" height={60} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="count" fill="var(--chart-1)" radius={[3, 3, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </Card>

        <Card title="Jobs per week">
          {trend.length === 0 ? (
            <EmptyState title="Not enough job history" hint="Weekly trends appear once a few jobs have been recorded." />
          ) : (
            <div className="chart-box">
              <ResponsiveContainer width="100%" height={260}>
                <LineChart data={trend}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="week" tick={{ fontSize: 10 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend />
                  <Line type="monotone" dataKey="jobs" stroke="var(--chart-1)" strokeWidth={2} name="Jobs" dot={false} />
                  <Line type="monotone" dataKey="success" stroke="var(--chart-2)" strokeWidth={2} name="Success" dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </Card>
      </div>

      <Card title="Per printer">
        {overview.perPrinter.length === 0 ? (
          <EmptyState title="No printers yet" hint="Add a printer on the dashboard to start collecting stats." />
        ) : (
          <Table>
            <thead>
              <tr>
                <th>Printer</th>
                <th>Jobs</th>
                <th>Success rate</th>
              </tr>
            </thead>
            <tbody>
              {overview.perPrinter.map((p) => (
                <tr key={p.printerId}>
                  <td>{p.name}</td>
                  <td>{p.jobs}</td>
                  <td>
                    <Badge tone={p.successRate >= 0.9 ? 'ok' : p.successRate >= 0.7 ? 'warn' : 'err'}>{fmtPct01(p.successRate)}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}
