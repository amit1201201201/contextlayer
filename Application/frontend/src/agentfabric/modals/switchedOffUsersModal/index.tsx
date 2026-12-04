// Deactivated and removed people the admin may bring back. Activate switches them on in every product; a removed
// person gets back the roles the removal took. Their work stays with whoever it was handed to.
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { activateEverywhere, useGetSwitchedOff } from "@/controllers/API/queries/auth/use-user-removal";
import useAlertStore from "@/stores/alertStore";

const ROLE = (r: string) => r.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

export default function SwitchedOffUsersModal({
  open, setOpen, onChanged,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  onChanged?: () => void;
}) {
  const list = useGetSwitchedOff(open);
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const activate = async (userId: string, principalId: string, name: string) => {
    setBusy(userId);
    setError(null);
    try {
      const { givenBack, helixError } = await activateEverywhere(userId, principalId);
      const roles = givenBack.filter((g) => g.role !== "consumer").map((g) => `${ROLE(g.role)} (${g.scope})`);
      setSuccessData({
        title: `${name} can sign in again.` + (roles.length ? ` Roles given back: ${roles.join(", ")}.` : ""),
      });
      if (helixError) setError(`Agent Fabric: done. Context Helix roles: ${helixError}`);
      await list.refetch();
      onChanged?.();
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || "Please try again.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && setOpen(o)}>
      <DialogContent className="max-w-2xl" onClick={(e) => e.stopPropagation()}>
        <DialogHeader>
          <DialogTitle>Deactivated & removed users</DialogTitle>
          <DialogDescription>
            Activate lets them sign in again. Someone who was removed gets back the roles they had; their work stays
            with whoever it was given to.
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-[60vh] space-y-2 overflow-y-auto pr-1">
          {list.isLoading && <div className="py-6 text-sm text-muted-foreground">Loading...</div>}
          {list.data && !list.data.length && (
            <div className="py-6 text-sm text-muted-foreground">Nobody is deactivated or removed.</div>
          )}
          {list.data?.map((u) => (
            <div key={u.principal_id} className="flex items-center gap-3 rounded-md border px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{u.name}</div>
                <div className="truncate text-xs text-muted-foreground">
                  {u.email} · {ROLE(u.role)}
                  {u.departments.length ? ` · ${u.departments.join(", ")}` : ""}
                  {u.since ? ` · since ${u.since.slice(0, 10)}` : ""}
                </div>
              </div>
              <Badge variant={u.state === "removed" ? "errorStatic" : "gray"} size="sm">
                {u.state === "removed" ? "Removed" : "Deactivated"}
              </Badge>
              <Button size="sm" disabled={!!busy} loading={busy === u.user_id}
                      onClick={() => activate(u.user_id, u.principal_id, u.name)}
                      data-testid={`btn-activate-${u.user_id}`}>
                Activate
              </Button>
            </div>
          ))}
          {error && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{error}</div>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)} disabled={!!busy}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
