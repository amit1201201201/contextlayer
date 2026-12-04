import { useEffect, useRef, useState } from "react";
import AlertDropdown from "@/alerts/alertDropDown";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import CustomAccountMenu from "@/customization/components/custom-AccountMenu";
import CustomAgentCoreCounts from "@/customization/components/custom-agentcore-counts";
import { CustomOrgSelector } from "@/customization/components/custom-org-selector";
import { CustomProductSelector } from "@/customization/components/custom-product-selector";
import { ENABLE_AGENTCORE } from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useTheme from "@/customization/hooks/use-custom-theme";
import {
  useGetApprovalNotifications,
  useMarkAllApprovalNotificationsRead,
  useMarkApprovalNotificationRead,
  useDeleteAllApprovalNotifications,
} from "@/controllers/API/queries/approvals";
import useAlertStore from "@/stores/alertStore";
import AgentMenu from "./components/AgentMenu";
import { ProductBrand } from "../../../../design/ProductBrand";

export default function AppHeader(): JSX.Element {
  const notificationCenter = useAlertStore((state) => state.notificationCenter);
  const navigate = useCustomNavigate();
  const [activeState, setActiveState] = useState<"notifications" | null>(null);
  const notificationRef = useRef<HTMLButtonElement | null>(null);
  const notificationContentRef = useRef<HTMLDivElement | null>(null);
  
  // Listen to sidebar state from localStorage or custom event
  const [sidebarOpen, setSidebarOpen] = useState(() => {
    const stored = localStorage.getItem("sidebar:state");
    return stored ? JSON.parse(stored) : true;
  });

  useTheme();
  const { data: approvalNotifications = [] } = useGetApprovalNotifications({
    refetchInterval: 10000,
    refetchOnWindowFocus: true,
  });
  const { mutate: markApprovalNotificationRead } = useMarkApprovalNotificationRead();
  const { mutate: markAllApprovalNotificationsRead } = useMarkAllApprovalNotificationsRead();
  const { mutate: deleteAllApprovalNotifications } = useDeleteAllApprovalNotifications();

  useEffect(() => {
    // Listen for sidebar state changes via custom event
    const handleSidebarChange = (e: CustomEvent) => {
      setSidebarOpen(e.detail.open);
    };

    window.addEventListener("sidebar-state-change" as any, handleSidebarChange);

    // Also listen to storage changes
    const handleStorageChange = () => {
      const stored = localStorage.getItem("sidebar:state");
      if (stored) {
        setSidebarOpen(JSON.parse(stored));
      }
    };

    window.addEventListener("storage", handleStorageChange);

    return () => {
      window.removeEventListener("sidebar-state-change" as any, handleSidebarChange);
      window.removeEventListener("storage", handleStorageChange);
    };
  }, []);

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      const target = event.target as Node;
      const isNotificationButton = notificationRef.current?.contains(target);
      const isNotificationContent =
        notificationContentRef.current?.contains(target);

      if (!isNotificationButton && !isNotificationContent) {
        setActiveState(null);
      }
    }

    document.addEventListener("mousedown", handleClickOutside);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, []);

  const unreadApprovalCount = approvalNotifications.filter((n) => !n.is_read).length;

  const getNotificationBadge = () => {
    const baseClasses = "absolute h-1 w-1 rounded-full bg-destructive";
    return notificationCenter || unreadApprovalCount > 0
      ? `${baseClasses} right-[0.3rem] top-[5px]`
      : "hidden";
  };

  return (
    <>
    <div
      className="product-app-header z-10 flex h-[56px] w-full items-center justify-between pr-5 pl-2.5"
      data-testid="app-header"
    >
      {/* Left Section */}
      <div
        className={`z-30 flex shrink-0 items-center gap-2`}
        data-testid="header_left_section_wrapper"
      >
        {/* THE BAR HAS TO SAY WHICH PRODUCT YOU ARE IN.
            A PwC mark on its own does not — both consoles carry it. The lockup
            is the same `hx-lockup` the Context Helix rail uses (`helix.css` is
            imported here), so the rule, the Charter face and the -0.016em
            tracking come from one place and cannot drift into two.

            `w-8` had to go: the button was 32px wide with a `px-3` child, so the
            logo already overflowed it and a wordmark would have been clipped. */}
        <Button
          unstyled
          onClick={() => navigate("/")}
          className="mr-1 flex items-center"
          data-testid="icon-ChevronLeft"
        >
          <div className="flex h-[56px] items-center px-3">
            <ProductBrand product="agentfabric" size="compact" collapsed={!sidebarOpen} />
          </div>
        </Button>

        {ENABLE_AGENTCORE && (
          <>
            <CustomOrgSelector />
            <CustomProductSelector />
          </>
        )}

      </div>

      {/* Middle Section */}
      <div className="absolute left-1/2 -translate-x-1/2">
        <AgentMenu />
      </div>

      {/* Right Section */}
      <div
        className={`relative left-3 z-30 flex shrink-0 items-center gap-3`}
        data-testid="header_right_section_wrapper"
      >
        <>
          <Button
            unstyled
            className="hidden items-center whitespace-nowrap pr-2 lg:inline"
          >
            <CustomAgentCoreCounts />
          </Button>
        </>
        <AlertDropdown
          notificationRef={notificationContentRef}
          onClose={() => {
            setActiveState(null);
            markAllApprovalNotificationsRead(undefined);
          }}
          serverNotifications={approvalNotifications}
          markServerNotificationRead={(id) =>
            markApprovalNotificationRead({ notificationId: id })
          }
          markAllServerNotificationsRead={() => deleteAllApprovalNotifications(undefined)}
        >
          <Button
            ref={notificationRef}
            unstyled
            onClick={() =>
              setActiveState((prev) =>
                prev === "notifications" ? null : "notifications",
              )
            }
            data-testid="notification_button"
          >
            <ShadTooltip
              content="Notifications and errors"
              side="bottom"
              styleClasses="z-10"
            >
              <div className="hit-area-hover group relative items-center rounded-md px-2 py-2 text-muted-foreground">
                <span className={getNotificationBadge()} />
                <ForwardedIconComponent
                  name="Bell"
                  className={`side-bar-button-size h-4 w-4 ${
                    activeState === "notifications"
                      ? "text-primary"
                      : "text-muted-foreground group-hover:text-primary"
                  }`}
                  strokeWidth={2}
                />
                <span className="hidden whitespace-nowrap">
                  Notifications
                </span>
              </div>
            </ShadTooltip>
          </Button>
        </AlertDropdown>
        <Separator
          orientation="vertical"
          className="my-auto h-7 dark:border-zinc-700"
        />

        <div className="flex">
          <CustomAccountMenu />
        </div>
      </div>
    </div>
    </>
  );
}
