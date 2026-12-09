import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Download, Search } from "lucide-react";
import { api, download } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { BAND } from "@/lib/format";
import { useAction, useDepartments, useFeatureAvailability, useStudents, type StudentQuery } from "@/lib/queries";
import type { Band, StudentRow } from "@/lib/types";
import { Button, Empty, ErrorNote, Field, Input, PageHeader, Segmented, Select, Sheet, Skeleton } from "@/ui/core";
import { RosterTable, type SortKey, type StudentActionKind } from "@/features/students/RosterTable";
import { FeatureNotice } from "@/features/availability/FeatureGate";
import { Dialog } from "@/ui/overlay";

interface AllocationOverview { mentors: { id: number; name: string; department_id: number; load: number; capacity: number; is_accepting: boolean }[] }
type StudentAction = { kind: StudentActionKind; student: StudentRow };

export default function Roster() {
  const { me } = useAuth();
  const role = me!.role;
  const availability = useFeatureAvailability();
  const riskInsightsConfigured = role !== "mentor"
    || availability.data?.features?.mentor_risk_insights?.status === "configured";
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [band, setBand] = useState<"all" | Band>("all");
  const [semester, setSemester] = useState<number | undefined>();
  const [dept, setDept] = useState<number | undefined>();
  const [unassigned, setUnassigned] = useState(false);
  const [sort, setSort] = useState<SortKey>("score");
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [page, setPage] = useState(1);
  const [studentAction, setStudentAction] = useState<StudentAction | null>(null);
  const [selectedMentor, setSelectedMentor] = useState("");
  useEffect(() => { const t = setTimeout(() => { setDebounced(q); setPage(1); }, 250); return () => clearTimeout(t); }, [q]);
  const params: StudentQuery = { q: debounced, band: band === "all" ? undefined : band, semester, department_id: dept, unassigned, sort, order, page, page_size: 50 };
  const { data, isLoading, error, refetch, isFetching } = useStudents(params);
  const allocation = useQuery({
    queryKey: ["allocation"],
    queryFn: () => api.get<AllocationOverview>("/allocation/overview"),
    enabled: studentAction?.kind === "transfer",
  });
  const depts = useDepartments(role === "admin");
  const closeStudentAction = () => { setStudentAction(null); setSelectedMentor(""); };
  const openStudentAction = (student: StudentRow, kind: StudentActionKind) => {
    setSelectedMentor("");
    setStudentAction({ student, kind });
  };
  const transferStudent = useAction((v: { student: StudentRow; mentor_id: number }) =>
    api.post("/allocation/assign", { student_id: v.student.id, mentor_id: v.mentor_id }), {
    success: "Mentor assignment updated",
    invalidate: [["students"], ["allocation"], ["users"]],
    onSuccess: closeStudentAction,
  });
  const unassignStudent = useAction((studentId: number) =>
    api.del(`/allocation/students/${studentId}`), {
    success: "Mentor unassigned",
    invalidate: [["students"], ["allocation"], ["users"]],
    onSuccess: closeStudentAction,
  });
  const deleteStudent = useAction((studentId: number) =>
    api.del(`/admin/students/${studentId}`), {
    success: "Student deleted",
    invalidate: [["students"], ["allocation"], ["users"]],
    onSuccess: closeStudentAction,
  });
  const eligibleMentors = studentAction?.kind === "transfer"
    ? allocation.data?.mentors.filter((mentor) =>
      mentor.department_id === studentAction.student.department_id &&
      mentor.id !== studentAction.student.mentor?.id &&
      mentor.is_accepting &&
      mentor.load < mentor.capacity,
    ) ?? []
    : [];
  const onSort = (k: SortKey) => { if (k === sort) setOrder(order === "asc" ? "desc" : "asc"); else { setSort(k); setOrder(k === "name" ? "asc" : "asc"); } };
  const title = role === "mentor" ? "Your mentees" : "All students";
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return (
    <>
      <PageHeader eyebrow={role === "mentor" ? "Roster" : "Students"} title={title}
        sub={role === "mentor" && !riskInsightsConfigured
          ? "Your mentees and mentoring activity remain available. Risk insights will appear when the required institutional data is available."
          : "Sorted lowest score first so the students who need you lead the list."}
        actions={<Button icon={<Download size={15} />} onClick={() => download(`/admin/exports/students${band !== "all" ? `?band=${band}` : ""}`, "mentoros_students.csv")}>Export CSV</Button>} />
      {role === "mentor" && !riskInsightsConfigured && (
        <div className="mb-4"><FeatureNotice feature="mentor_risk_insights" /></div>
      )}
      <Sheet pad={false}>
        <div className="flex flex-col gap-3 border-b border-rule/10 p-4 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-graphite" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by name, USN or email" className="pl-9" aria-label="Search students" />
          </div>
          {(role !== "mentor" || riskInsightsConfigured) && (
            <Segmented layoutId="band-filter" value={band} onChange={(v) => { setBand(v); setPage(1); }}
              options={[{ value: "all", label: "All" }, ...(["coral", "amber", "green", "insufficient_data"] as Band[]).map((b) => ({ value: b, label: BAND[b].short }))]} />
          )}
          <Select value={semester ?? ""} onChange={(e) => { setSemester(Number(e.target.value) || undefined); setPage(1); }} className="lg:w-36" aria-label="Semester">
            <option value="">All semesters</option>{[1, 3, 5, 7].map((s) => <option key={s} value={s}>Semester {s}</option>)}
          </Select>
          {role === "admin" && (
            <Select value={dept ?? ""} onChange={(e) => { setDept(Number(e.target.value) || undefined); setPage(1); }} className="lg:w-44" aria-label="Department">
              <option value="">All departments</option>{depts.data?.map((d) => <option key={d.id} value={d.id}>{d.code}</option>)}
            </Select>
          )}
          {role !== "mentor" && (
            <label className="flex items-center gap-2 whitespace-nowrap text-[13px]"><input type="checkbox" checked={unassigned} onChange={(e) => { setUnassigned(e.target.checked); setPage(1); }} className="accent-[rgb(var(--pen))]" />Unassigned only</label>
          )}
        </div>
        {error ? <div className="p-4"><ErrorNote error={error} retry={() => refetch()} /></div> : isLoading ? (
          <div className="space-y-2 p-4">{Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-12" />)}</div>
        ) : data!.items.length ? (
          <div className={isFetching ? "opacity-70 transition-opacity" : ""}>
            <RosterTable
              rows={data!.items}
              sort={sort}
              order={order}
              onSort={onSort}
              showMentor={role !== "mentor"}
              showDept={role === "admin"}
              showRiskMetrics={riskInsightsConfigured}
              showActions={role === "admin"}
              onStudentAction={role === "admin" ? openStudentAction : undefined}
            />
          </div>
        ) : <Empty title="No students match" body="Try clearing a filter." />}
        {data && data.total > data.page_size && (
          <div className="flex items-center justify-between border-t border-rule/10 px-4 py-3 text-sm">
            <span className="text-graphite">{data.total} students · page {page} of {pages}</span>
            <div className="flex gap-2"><Button size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button><Button size="sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button></div>
          </div>
        )}
        {data && data.total <= data.page_size && <div className="border-t border-rule/10 px-4 py-3 text-sm text-graphite">{data.total} student{data.total === 1 ? "" : "s"}</div>}
      </Sheet>
      <Dialog open={studentAction?.kind === "transfer"} onOpenChange={(v) => !v && closeStudentAction()}
        title="Transfer mentor"
        description={studentAction?.kind === "transfer" ? `${studentAction.student.name} · ${studentAction.student.usn}` : ""}
        footer={<><Button variant="ghost" onClick={closeStudentAction}>Cancel</Button><Button variant="pen" loading={transferStudent.isPending} disabled={!selectedMentor} onClick={() => {
          if (studentAction?.kind === "transfer") {
            transferStudent.mutate({ student: studentAction.student, mentor_id: Number(selectedMentor) });
          }
        }}>Transfer</Button></>}>
        {allocation.error ? <ErrorNote error={allocation.error} retry={() => allocation.refetch()} /> : allocation.isLoading ? <p className="text-sm text-graphite">Loading available mentors…</p> : eligibleMentors.length ? (
          <Field label="Available mentor">
            <Select value={selectedMentor} onChange={(e) => setSelectedMentor(e.target.value)}>
              <option value="">Choose a mentor</option>
              {eligibleMentors.map((mentor) => <option key={mentor.id} value={mentor.id}>{mentor.name} · {mentor.capacity - mentor.load} seats available</option>)}
            </Select>
          </Field>
        ) : <p className="text-sm text-graphite">There are no available mentors with capacity in this student's department.</p>}
      </Dialog>
      <Dialog open={studentAction?.kind === "unassign"} onOpenChange={(v) => !v && closeStudentAction()}
        title="Unassign mentor"
        description={studentAction?.kind === "unassign" ? `Remove the current mentor assignment for ${studentAction.student.name}?` : ""}
        footer={<><Button variant="ghost" onClick={closeStudentAction}>Cancel</Button><Button variant="danger" loading={unassignStudent.isPending} onClick={() => {
          if (studentAction?.kind === "unassign") unassignStudent.mutate(studentAction.student.id);
        }}>Unassign</Button></>}>
        <p className="text-sm text-graphite">The student record and history will be kept. Only the mentor assignment will be removed.</p>
      </Dialog>
      <Dialog open={studentAction?.kind === "delete"} onOpenChange={(v) => !v && closeStudentAction()}
        title="Delete student"
        description={studentAction?.kind === "delete" ? `Permanently delete ${studentAction.student.name} (${studentAction.student.usn})?` : ""}
        footer={<><Button variant="ghost" onClick={closeStudentAction}>Cancel</Button><Button variant="danger" loading={deleteStudent.isPending} onClick={() => {
          if (studentAction?.kind === "delete") deleteStudent.mutate(studentAction.student.id);
        }}>Delete student</Button></>}>
        <p className="text-sm text-critical">This permanently removes the student profile, linked sign-in account if present, and associated records. This action cannot be undone.</p>
      </Dialog>
    </>
  );
}
