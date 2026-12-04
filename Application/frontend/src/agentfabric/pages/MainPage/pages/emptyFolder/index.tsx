import { useState } from "react";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { useCanDeploy } from "@/pages/CodedAppsPage";
import NewCodedAppDialog from "@/pages/CodedAppsPage/new-app-dialog";
import {
  useCodedAppsVisible,
  useProjectId,
} from "@/pages/CodedAppsPage/project-tabs";
import { useFolderStore } from "@/stores/foldersStore";

type EmptyFolderProps = {
  setOpenModal: (open: boolean) => void;
  allowCreateInProject: boolean;
};

export const EmptyFolder = ({
  setOpenModal,
  allowCreateInProject,
}: EmptyFolderProps) => {
  const folders = useFolderStore((state) => state.folders);
  // Coded apps (decision D12): a second way to start, only when the feature is on.
  const appsVisible = useCodedAppsVisible();
  const canDeploy = useCanDeploy();
  const canCreateApp = appsVisible && canDeploy && allowCreateInProject;
  const projectId = useProjectId();
  const [creatingApp, setCreatingApp] = useState(false);

  return (
    <div className="m-0 flex w-full justify-center">
      <div className="absolute top-1/2 flex w-full -translate-y-1/2 flex-col items-center justify-center gap-2">
        <h3
          className="pt-5 font-chivo text-2xl font-semibold"
          data-testid="mainpage_title"
        >
          {folders?.length > 1 ? "Empty project" : "Start building"}
        </h3>
        <p className="pb-5 text-sm text-secondary-foreground">
          Begin with a template, or start from scratch.
        </p>
        <div className="flex gap-3">
          {allowCreateInProject && (
            <Button
              variant="default"
              onClick={() => setOpenModal(true)}
              id="new-project-btn"
              data-testid="new_project_btn_empty_page"
            >
              <ForwardedIconComponent
                name="plus"
                aria-hidden="true"
                className="h-4 w-4"
              />
              <span className="whitespace-nowrap font-semibold">New Agent</span>
            </Button>
          )}
          {canCreateApp && (
            <Button
              variant="outline"
              onClick={() => setCreatingApp(true)}
              data-testid="new_coded_app_empty_page"
            >
              <ForwardedIconComponent
                name="Code"
                aria-hidden="true"
                className="h-4 w-4"
              />
              <span className="whitespace-nowrap font-semibold">
                New Coded App
              </span>
            </Button>
          )}
        </div>
      </div>
      {canCreateApp && (
        <NewCodedAppDialog
          open={creatingApp}
          setOpen={setCreatingApp}
          projectId={projectId}
        />
      )}
    </div>
  );
};

export default EmptyFolder;
