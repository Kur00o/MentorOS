import { useEffect, useMemo, useRef, useState } from "react";
import { MoreVertical, Search, Trash2, UserMinus, Users, ArrowLeftRight } from "lucide-react";
import type { AllocationStudent, PlatformUser, Role } from "@/types";
import { ROLE_LABEL } from "@/api";
import {
  deleteStudentRecord,
  getAllocationMentors,
  getAllocations,
  transferStudentMentor,
  unassignStudent,
} from "@/api";
import { Avatar, Badge, Button, EmptyState, Modal } from "@/components/primitives";
import { daysAgoLabel, cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import { toast } from "@/store/useToast";
import { useAsync } from "@/lib/useAsync";

type RoleFilter = "all" | Role;

const STATUS_TONE = {
  active: "green",
  invited: "azure",
  suspended: "coral",
} as const;

export function UserTable({ users }: { users: PlatformUser[] }) {
  const [query, setQuery] = useState("");
  const [role, setRole] = useState<RoleFilter>("all");
  const [tableUsers, setTableUsers] = useState(users);
  const activeRole = useAppStore((state) => state.activeRole);
  const allocations = useAsync(() => getAllocations(), []);
  const mentorData = useAsync(() => getAllocationMentors(), []);
  const [menuUserId, setMenuUserId] = useState<string | null>(null);
  const [transferUser, setTransferUser] = useState<PlatformUser | null>(null);
  const [selectedMentorId, setSelectedMentorId] = useState("");
  const [confirmation, setConfirmation] = useState<{ type: "unassign" | "delete"; user: PlatformUser } | null>(null);
  const [busy, setBusy] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menuUserId) return;
    const close = (event: MouseEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenuUserId(null);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [menuUserId]);

  const allocationByUserId = useMemo(() => {
    const map = new Map<string, AllocationStudent>();
    (allocations.data ?? []).forEach((student) => {
      map.set(`usr-${student.id}`, student);
    });
    return map;
  }, [allocations.data]);

  useEffect(() => {
    setTableUsers(users);
  }, [users]);

  const openTransfer = (user: PlatformUser) => {
    const allocation = allocationByUserId.get(user.id);
    setMenuUserId(null);
    setTransferUser(user);
    setSelectedMentorId(allocation?.mentor_id || "");
  };

  const confirmTransfer = async () => {
    if (!transferUser || !selectedMentorId) return;
    const allocation = allocationByUserId.get(transferUser.id);
    if (!allocation) {
      toast.error("Student allocation data is unavailable.");
      return;
    }
    setBusy(true);
    try {
      await transferStudentMentor(allocation.id, selectedMentorId);
      allocations.reload();
      toast.success(`${transferUser.name} was assigned to a new mentor.`);
      setTransferUser(null);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Transfer failed.");
    } finally {
      setBusy(false);
    }
  };

  const confirmAction = async () => {
    if (!confirmation) return;
    const allocation = allocationByUserId.get(confirmation.user.id);
    if (!allocation) {
      toast.error("Student allocation data is unavailable.");
      return;
    }
    setBusy(true);
    try {
      if (confirmation.type === "unassign") {
        await unassignStudent(allocation.id);
        allocations.reload();
        toast.success(`${confirmation.user.name} was unassigned.`);
      } else {
        await deleteStudentRecord(allocation.id);
        allocations.reload();
        toast.success(`${confirmation.user.name} was permanently deleted.`);
        setTableUsers((current) => current.filter((user) => user.id !== confirmation.user.id));
      }
      setConfirmation(null);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  };

  const filters: Array<{ key: RoleFilter; label: string }> = [
    { key: "all", label: "All" },
    { key: "student", label: "Students" },
    { key: "mentor", label: "Mentors" },
    { key: "hod", label: "HODs" },
    { key: "admin", label: "Admins" },
  ];

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tableUsers.filter((u) => {
      if (role !== "all" && u.role !== role) return false;
      if (!q) return true;
      return u.name.toLowerCase().includes(q) || u.email.toLowerCase().includes(q);
    });
  }, [tableUsers, query, role]);

  return (
    <div className="glass-quiet overflow-hidden">
      <div className="flex flex-col gap-3 border-b border-ink/8 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="relative sm:w-72">
          <Search size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-soft" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search people by name or email"
            aria-label="Search users"
            className="h-10 w-full rounded-sm border border-ink/8 bg-white/70 pl-9 pr-3 text-body text-ink placeholder:text-ink-soft/60 focus:border-azure-500 focus:outline-none focus:ring-2 focus:ring-azure-200"
          />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {filters.map((f) => (
            <button
              key={f.key}
              type="button"
              onClick={() => setRole(f.key)}
              className={cn(
                "rounded-full border px-3 py-1.5 text-caption transition-colors",
                role === f.key
                  ? "border-azure-500 bg-azure-200/60 font-medium text-azure-600"
                  : "border-ink/8 bg-white/60 text-ink-soft hover:text-ink",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {visible.length === 0 ? (
        <EmptyState
          icon={<Users size={22} />}
          title="No people match"
          body="Try a different search term or role filter."
        />
      ) : (
        <div className="max-h-[520px] overflow-auto">
          <table className="w-full min-w-[640px] border-collapse">
            <thead className="sticky top-0 z-10 bg-snow/85 backdrop-blur">
              <tr className="border-b border-ink/8 text-left text-caption font-semibold uppercase tracking-wide text-ink-soft">
                <th className="px-4 py-2.5">Person</th>
                <th className="px-3 py-2.5">Role</th>
                <th className="hidden px-3 py-2.5 sm:table-cell">Dept</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="hidden px-3 py-2.5 md:table-cell">Last active</th>
                {activeRole === "admin" && (
                  <th className="w-16 px-3 py-2.5 text-right">Actions</th>
                )}
              </tr>
            </thead>
            <tbody>
              {visible.map((u) => (
                <tr key={u.id} className="border-b border-ink/8 transition-colors hover:bg-azure-200/20">
                  <td className="px-4 py-2.5">
                    <div className="flex items-center gap-3">
                      <Avatar name={u.name} size="sm" />
                      <div className="min-w-0">
                        <div className="truncate text-body text-ink">{u.name}</div>
                        <div className="truncate text-caption text-ink-soft">{u.email}</div>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-2.5">
                    <Badge tone={u.role === "admin" || u.role === "hod" ? "azure" : "neutral"}>
                      {ROLE_LABEL[u.role]}
                    </Badge>
                  </td>
                  <td className="hidden px-3 py-2.5 text-caption text-ink-soft sm:table-cell">
                    {u.department_code}
                  </td>
                  <td className="px-3 py-2.5">
                    <Badge tone={STATUS_TONE[u.status]} dot>
                      <span className="capitalize">{u.status}</span>
                    </Badge>
                  </td>
                  <td className="hidden px-3 py-2.5 text-caption text-ink-soft md:table-cell">
                    {daysAgoLabel(u.last_active)}
                  </td>
                  {activeRole === "admin" && u.role === "student" && (
                    <td className="relative px-3 py-2.5 text-right">
                      <button
                        type="button"
                        aria-label={`Actions for ${u.name}`}
                        aria-expanded={menuUserId === u.id}
                        onClick={() => setMenuUserId((current) => current === u.id ? null : u.id)}
                        className="rounded-sm p-1.5 text-ink-soft hover:bg-ink/5 hover:text-ink"
                      >
                        <MoreVertical size={17} />
                      </button>
                      {menuUserId === u.id && (
                        <div ref={menuRef} className="absolute right-8 top-10 z-30 w-44 rounded-md border border-ink/8 bg-white p-1 text-left shadow-xl">
                          <button type="button" onClick={() => openTransfer(u)} className="flex w-full items-center gap-2 rounded-sm px-3 py-2 text-caption text-azure-600 hover:bg-azure-200/40">
                            <ArrowLeftRight size={15} /> Transfer Mentor
                          </button>
                          {allocationByUserId.get(u.id)?.status === "allocated" && (
                            <button type="button" onClick={() => { setMenuUserId(null); setConfirmation({ type: "unassign", user: u }); }} className="flex w-full items-center gap-2 rounded-sm px-3 py-2 text-caption text-ink-soft hover:bg-ink/5">
                              <UserMinus size={15} /> Unassign
                            </button>
                          )}
                          <button type="button" onClick={() => { setMenuUserId(null); setConfirmation({ type: "delete", user: u }); }} className="flex w-full items-center gap-2 rounded-sm px-3 py-2 text-caption text-red-600 hover:bg-red-50">
                            <Trash2 size={15} /> Delete Student
                          </button>
                        </div>
                      )}
                    </td>
                  )}
                  {activeRole === "admin" && u.role !== "student" && (
                    <td />
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <Modal
        open={Boolean(transferUser)}
        onClose={() => setTransferUser(null)}
        title="Transfer Student"
        description={transferUser ? `Select a new mentor for ${transferUser.name}.` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setTransferUser(null)}>Cancel</Button>
            <Button onClick={confirmTransfer} disabled={!selectedMentorId || busy}>Transfer</Button>
          </>
        }
      >
        <label className="block text-caption font-medium text-ink">
          Mentor
          <select
            value={selectedMentorId}
            onChange={(event) => setSelectedMentorId(event.target.value)}
            className="mt-2 h-10 w-full rounded-sm border border-ink/10 bg-white px-3 text-body text-ink"
          >
            {(mentorData.data ?? [])
              .filter((mentor) => mentor.department_code === transferUser?.department_code)
              .filter((mentor) => mentor.id !== allocationByUserId.get(transferUser?.id ?? "")?.mentor_id)
              .filter((mentor) => mentor.current_mentees < mentor.max_mentees)
              .map((mentor) => (
                <option key={mentor.id} value={mentor.id}>{mentor.name} ({mentor.department_code})</option>
              ))}
          </select>
        </label>
      </Modal>

      <Modal
        open={Boolean(confirmation)}
        onClose={() => setConfirmation(null)}
        title={confirmation?.type === "delete" ? "Delete Student" : "Unassign Student"}
        description={
          confirmation?.type === "delete"
            ? `Permanently delete ${confirmation.user.name}? This cannot be undone.`
            : confirmation
              ? `Remove the mentor assignment for ${confirmation.user.name}?`
              : undefined
        }
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmation(null)}>Cancel</Button>
            <Button variant={confirmation?.type === "delete" ? "danger" : "primary"} onClick={confirmAction} disabled={busy}>
              {confirmation?.type === "delete" ? "Delete Student" : "Unassign"}
            </Button>
          </>
        }
      >
        <p className="text-caption text-ink-soft">
          {confirmation?.type === "delete"
            ? "The student record and related meeting records will be permanently removed."
            : "The student record will be preserved."}
        </p>
      </Modal>
    </div>
  );
}
