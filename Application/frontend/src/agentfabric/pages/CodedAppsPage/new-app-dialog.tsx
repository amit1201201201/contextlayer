import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  apiError,
  useCreateCodedApp,
} from "@/controllers/API/queries/coded-apps";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAlertStore from "@/stores/alertStore";

// Same rule as helix.yaml `name:` (agenthelix spec): it becomes part of every Azure resource name.
const NAME = /^[a-z]([a-z0-9-]*[a-z0-9])?$/;

export default function NewCodedAppDialog({
  open,
  setOpen,
  projectId,
  onCreated,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  projectId: string;
  onCreated?: () => void;
}) {
  const navigate = useCustomNavigate();
  const setErrorData = useAlertStore((s) => s.setErrorData);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useCreateCodedApp();

  const nameOk = name.length >= 2 && name.length <= 24 && NAME.test(name);

  const submit = () => {
    if (!nameOk) return;
    create.mutate(
      {
        name,
        description: description.trim() || undefined,
        project_id: projectId,
      },
      {
        onSuccess: (app) => {
          setOpen(false);
          onCreated?.();
          // Back to the project's Coded Apps tab, where the new app's card shows how to deploy it.
          navigate(
            `/coded-apps/folder/${projectId}?created=${app.id}`,
          );
        },
        onError: (error) =>
          setErrorData({
            title: "Could not create the app",
            list: [apiError(error)],
          }),
      },
    );
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>New coded application</DialogTitle>
          <DialogDescription>
            Bring your own code: any framework, one or more services. Agent
            Helix builds, hosts and signs users in.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-5 py-2">
          <div className="grid gap-2">
            <Label htmlFor="coded-app-name">App name</Label>
            <Input
              id="coded-app-name"
              value={name}
              onChange={(e) => setName(e.target.value.toLowerCase())}
              placeholder="support-desk"
              autoFocus
            />
            <p
              className={`text-xs ${name && !nameOk ? "text-destructive" : "text-muted-foreground"}`}
            >
              2-24 lowercase letters, digits and hyphens. It must match{" "}
              <code>name:</code> in helix.yaml.
            </p>
          </div>
          <div className="grid gap-2">
            <Label htmlFor="coded-app-description">
              Description (optional)
            </Label>
            <Input
              id="coded-app-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="What the app does"
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            onClick={submit}
            disabled={!nameOk}
            loading={create.isPending}
            data-testid="create-coded-app"
          >
            Create app
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
