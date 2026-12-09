import { useEffect, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { supabase } from "@/lib/supabase";
import { Button, Field, Input } from "@/ui/core";
import { Dialog } from "@/ui/overlay";

export const MIN_PASSWORD = 10;

/** Set by the API whenever an admin gives or resets a password (role default,
 *  temporary or chosen); cleared when the person picks their own. */
export function mustChangePassword(session: Session | null): boolean {
  return session?.user?.user_metadata?.must_change_password === true;
}

/** Accounts that only ever signed in with Google have no password to change. */
export function hasPasswordLogin(session: Session | null): boolean {
  const meta = session?.user?.app_metadata ?? {};
  const providers: string[] = meta.providers ?? (meta.provider ? [meta.provider] : []);
  return providers.includes("email");
}

/** Change your own password. `forced`: shown after signing in with an
 *  admin-set password; it cannot be dismissed, only completed or signed out of. */
export function ChangePasswordDialog({ open, onOpenChange, forced = false }: { open: boolean; onOpenChange: (v: boolean) => void; forced?: boolean }) {
  const { me, session, signOut } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (open) { setCurrent(""); setNext(""); setConfirm(""); setError(null); } }, [open]);

  const email = session?.user?.email ?? me?.email ?? "";
  const blocked = me?.is_synthetic
    ? "Demo accounts share one password, so it can't be changed here."
    : !hasPasswordLogin(session) ? "You sign in with Google, so there is no MentorOS password to change." : null;

  const submit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    setError(null);
    if (!supabase || blocked) return;
    if (!forced && !current) return setError("Enter your current password.");
    if (next.length < MIN_PASSWORD) return setError(`Use at least ${MIN_PASSWORD} characters.`);
    if (next !== confirm) return setError("The two new passwords don't match.");
    if (!forced && next === current) return setError("Choose a password different from your current one.");
    setBusy(true);
    try {
      if (!forced) {
        // Confirm it's really the account holder before changing anything.
        const { error: err } = await supabase.auth.signInWithPassword({ email, password: current });
        if (err) return setError("Your current password is incorrect.");
      }
      const { error: err } = await supabase.auth.updateUser({ password: next, data: { must_change_password: false } });
      if (err) return setError(/different from the old/i.test(err.message) ? "Choose a password different from your current one." : err.message);
      toast.success("Password changed");
      onOpenChange(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={forced ? () => {} : onOpenChange}
      title={forced ? "Choose your own password" : "Change password"}
      description={forced
        ? "You signed in with a password set by an administrator. Choose your own before continuing; nobody else will know it."
        : `For ${email}. You stay signed in on this device.`}
      footer={<>
        {forced
          ? <Button variant="ghost" onClick={() => signOut()}>Sign out</Button>
          : <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>}
        <Button variant="ink" loading={busy} disabled={!!blocked} onClick={() => submit()}>{forced ? "Save and continue" : "Change password"}</Button>
      </>}
    >
      {blocked ? <p className="text-sm text-graphite">{blocked}</p> : (
        <form onSubmit={submit} className="space-y-4" noValidate>
          {!forced && (
            <Field label="Current password" htmlFor="pw-current">
              <Input id="pw-current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
            </Field>
          )}
          <Field label="New password" htmlFor="pw-new" hint={`At least ${MIN_PASSWORD} characters.`}>
            <Input id="pw-new" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          </Field>
          <Field label="Repeat new password" htmlFor="pw-confirm">
            <Input id="pw-confirm" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          </Field>
          {error && <p role="alert" className="rounded-md bg-critical-wash px-3 py-2 text-sm text-critical">{error}</p>}
          <button type="submit" className="hidden" aria-hidden tabIndex={-1} />
        </form>
      )}
    </Dialog>
  );
}

/** Mounted once in the signed-in shell: blocks the app until an admin-set
 *  password has been replaced. */
export function ForcedPasswordChange() {
  const { session, me } = useAuth();
  const required = mustChangePassword(session) && hasPasswordLogin(session) && !me?.is_synthetic;
  return <ChangePasswordDialog open={required} onOpenChange={() => {}} forced />;
}
