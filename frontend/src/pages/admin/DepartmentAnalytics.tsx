import { useState } from "react";
import { Link } from "react-router-dom";
import { Construction, RefreshCw, Sparkles } from "lucide-react";
import { api } from "@/lib/api";
import { BAND, cn } from "@/lib/format";
import { STAFF_INVALIDATE, useAction, useDepartments, useDeptAnalytics } from "@/lib/queries";
import { Avatar, Button, Empty, ErrorNote, Meter, PageHeader, Readout, Reveal, Select, Sheet } from "@/ui/core";
import { BandStrata } from "@/ui/charts";
import { PageSkeleton } from "@/pages/student/StudentHome";
import { askCompanion } from "@/pages/staff/StudentDetail";

function ComingSoon() {
  return <Empty icon={<Construction size={18} />} title="Coming soon" body="This visualization is being prepared for your institution." />;
}

export default function DepartmentAnalytics() {
  const depts = useDepartments();
  const [dept, setDept] = useState<number | undefined>(undefined);
  const { data: a, isLoading, error, refetch } = useDeptAnalytics(dept);
  const recompute = useAction(() => api.post<{ count: number }>(`/admin/scores/recompute${dept ? `?department_id=${dept}` : ""}`), {
    success: (r) => `Recomputed ${(r as { count: number }).count} scores`, invalidate: STAFF_INVALIDATE,
  });
  if (isLoading) return <PageSkeleton />;
  if (error || !a) return <ErrorNote error={error} retry={() => refetch()} />;
  const k = a.kpis;
  return (
    <>
      <PageHeader eyebrow={`${a.department?.code ?? "Institution"} · ${a.period}`} title={a.department?.name ?? "All departments"}
        sub={<>{k.students} active students · {k.mentors} mentors</>}
        actions={<>
          <Select value={dept ?? ""} onChange={(e) => setDept(Number(e.target.value) || undefined)} className="w-48" aria-label="Department">
            <option value="">All departments</option>{depts.data?.map((d) => <option key={d.id} value={d.id}>{d.code} · {d.name}</option>)}
          </Select>
          <Button variant="soft" icon={<Sparkles size={15} />} onClick={() => askCompanion("Give me a department summary")}>Summarise</Button>
          <Button icon={<RefreshCw size={15} />} loading={recompute.isPending} onClick={() => recompute.mutate(undefined)}>Recompute</Button>
        </>} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Readout label="At risk" value={k.at_risk} tone="amber" hint={`${k.coral} critical`} />
        <Readout label="Attendance" value={k.avg_attendance} digits={1} suffix="%" />
        <Readout label="Unassigned" value={k.unassigned} tone={k.unassigned ? "amber" : "green"} hint={<Link className="text-pen hover:underline" to="/admin/allocation">Allocate →</Link>} />
        <Readout label="Met in 45 days" value={k.meeting_coverage} suffix="%" hint={`${k.high_alerts} high alerts open`} />
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-[1.6fr_1fr]">
        <Sheet label="Cohort strata" title="How the department moved, week by week">
          <ComingSoon />
        </Sheet>
        <Sheet label="Department signal" title="Average score trace">
          <ComingSoon />
        </Sheet>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-[1fr_1fr_1fr]">
        <Reveal><Sheet label="Semester × band" title="Where risk concentrates">
          <ComingSoon />
        </Sheet></Reveal>
        <Reveal delay={0.05}><Sheet label="Distribution" title="Score histogram">
          <ComingSoon />
        </Sheet></Reveal>
        <Reveal delay={0.1}><Sheet label="Early warnings" title="Most common alerts">
          <ComingSoon />
        </Sheet></Reveal>
      </div>

      <Reveal className="mt-4">
        <Sheet label="Mentor workload" title="Load, coverage and outcomes" pad={false}>
          <div className="overflow-x-auto px-2 pb-3">
            <table className="w-full min-w-[600px] text-sm">
              <thead><tr className="border-b border-rule/10">{["Mentor", "Load", "Bands", "Sessions 30d", "Coverage", "Alerts"].map((h) => <th key={h} className="readout px-3 py-2.5 text-left font-normal">{h}</th>)}</tr></thead>
              <tbody>
                {a.mentors.filter((m) => m.capacity > 0 || m.load > 0).map((m) => (
                  <tr key={m.id} className="border-b border-rule/[0.07]">
                    <td className="px-3 py-3"><div className="flex items-center gap-2.5"><Avatar name={m.name} src={m.avatar_url} size={28} /><div><div className="font-medium">{m.name}</div><div className="text-xs text-graphite">{m.designation}</div></div></div></td>
                    <td className="px-3"><div className="w-28"><div className="tnum mb-1 text-xs">{m.load}/{m.capacity}</div><Meter value={m.load} max={Math.max(1, m.capacity)} color={m.load >= m.capacity ? BAND.amber.ink : "rgb(var(--ink))"} height={5} /></div></td>
                    <td className="px-3"><div className="w-32"><BandStrata counts={m.bands} height={8} showLegend={false} /></div></td>
                    <td className="tnum px-3">{m.meetings_30d}</td>
                    <td className={cn("tnum px-3", m.coverage < 50 && "text-critical")}>{m.coverage}%</td>
                    <td className="tnum px-3">{m.open_alerts}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Sheet>
      </Reveal>
    </>
  );
}
