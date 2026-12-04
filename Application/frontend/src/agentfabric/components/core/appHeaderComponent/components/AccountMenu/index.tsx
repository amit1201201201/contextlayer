import { FaDiscord, FaGithub } from "react-icons/fa";
import { ForwardedIconComponent } from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { useLogout } from "@/controllers/API/queries/auth";
import { CustomProfileIcon } from "@/customization/components/custom-profile-icon";
import { ENABLE_AGENTCORE } from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDarkStore } from "@/stores/darkStore";
import { stripReleaseStageFromVersion } from "@/utils/utils";
import {
  HeaderMenu,
  HeaderMenuItemButton,
  HeaderMenuItemLink,
  HeaderMenuItems,
  HeaderMenuToggle,
} from "../HeaderMenu";
import ThemeButtons from "../ThemeButtons";
import useAuthStore from "@/stores/authStore";
import { useContext } from "react";
import { AuthContext } from "@/contexts/authContext";
import { useTranslation } from "react-i18next";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { resolvePreferredLocale, SUPPORTED_LOCALES } from "@/i18n";

export const AccountMenu = () => {
  const { t, i18n } = useTranslation();
  const version = useDarkStore((state) => state.version);
  const latestVersion = useDarkStore((state) => state.latestVersion);
  const currentReleaseVersion = useDarkStore((state) => state.currentReleaseVersion);
  const navigate = useCustomNavigate();
  const { mutate: mutationLogout } = useLogout();
  const { permissions, role, userData } = useContext(AuthContext);
  const can = (permissionKey: string) => permissions?.includes(permissionKey);
  const username = (userData?.username || t("User")).trim();
  const fallbackName = username.includes("@") ? username.split("@")[0] : username;
  const displayName = (fallbackName || t("User")).trim();
  const email = (userData?.email || (username.includes("@") ? username : "")).trim();
  const organizationName = userData?.organization_name || t("N/A");
  const departmentName = userData?.department_name || t("N/A");
  const normalizedRole = (role ?? "").toLowerCase();
  const displayRole = role ? role.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) : t("N/A");
  const showOrganization = role !== "root";
  const showDepartment = ["department_admin", "developer", "business_user"].includes(normalizedRole);
  const initialsSource = displayName.replace(/\s+/g, "");
  const initials = (initialsSource.slice(0, 2) || t("US")).toUpperCase();

  const selectedLanguage = resolvePreferredLocale(i18n.resolvedLanguage);
  const languageOptions = SUPPORTED_LOCALES.map((locale) => {
    const languageCode = locale.split("-")[0];
    const languageName = new Intl.DisplayNames([locale], {
      type: "language",
    }).of(languageCode);
    return {
      value: locale,
      label: languageName ? `${languageName} (${locale})` : locale,
    };
  });

  const handleLogout = () => {
    mutationLogout();
  };

  const handleLanguageChange = (language: string) => {
    void i18n.changeLanguage(language);
    localStorage.setItem("locale", language);
  };

  const isLatestVersion = (() => {
    if (!version || !latestVersion) return false;

    const currentBaseVersion = stripReleaseStageFromVersion(version);
    const latestBaseVersion = stripReleaseStageFromVersion(latestVersion);

    return currentBaseVersion === latestBaseVersion;
  })();
  const visibleVersion = currentReleaseVersion || version || "-";

  return (
    <HeaderMenu>
      <HeaderMenuToggle bare>
        {/* THE SAME IDENTITY CHIP CONTEXT HELIX SHOWS, and deliberately the same
            markup rather than something that resembles it.

            A bare 24px circle says a session exists; it does not say whose, or
            with what authority. Every action in this product is stamped with the
            role that authorised it, so the bar naming that role is not
            decoration — it is the answer to "which of my roles am I about to act
            with", asked before the action rather than after.

            The `rounded-full` classes are carried for parity with the Helix
            chip and are OVERRIDDEN by the design system's rule 1 — `[data-product]
            *` squares everything, with `.hx-round` as the documented opt-in.
            Both products therefore show a square avatar, which is the intended
            house style; the classes are kept so the two files stay diffable and
            so opting either one back in is a single `.hx-round`. */}
        <div
          className="hx-round btn-pwc-press flex items-center gap-2.5 rounded-full border border-border bg-background py-1 pl-1 pr-3 transition-colors hover:border-foreground/25 hover:bg-muted"
          data-testid="user-profile-settings"
        >
          <span
            className="hx-round flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[10px] font-bold tracking-[0.02em] text-white ring-1 ring-inset ring-white/25"
            style={{ background: "linear-gradient(135deg,#D04A02,#EB8C00)" }}
          >
            {initials}
          </span>
          <span className="hidden whitespace-nowrap text-left leading-tight sm:block">
            <span className="block text-[12px] font-semibold text-foreground">
              {displayName}
            </span>
            <span className="block text-[10px] font-medium text-brand-600">
              {displayRole}
            </span>
          </span>
          <ForwardedIconComponent
            name="ChevronDown"
            className="h-[13px] w-[13px] text-muted-foreground"
          />
        </div>
      </HeaderMenuToggle>
      <HeaderMenuItems position="right" classNameSize="w-[300px]">
        <div className="divide-y divide-foreground/10">
          <div className="px-4 py-3">
            <div className="flex items-center gap-3">
              <div className="hx-round flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-xxs font-semibold text-primary-foreground">
                {initials}
              </div>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-semibold leading-4 text-foreground">
                  {displayName}
                </div>
                {email ? (
                  <ShadTooltip
                    content={email}
                    side="bottom"
                    align="start"
                    styleClasses="max-w-none whitespace-normal break-all bg-popover text-popover-foreground border border-border shadow-md"
                  >
                    <div
                      className="truncate pt-0.5 text-xxs text-muted-foreground"
                      title={email}
                    >
                      {email}
                    </div>
                  </ShadTooltip>
                ) : null}
              </div>
            </div>
            <div className="mt-2 grid grid-cols-[84px_1fr] items-center gap-x-2 gap-y-0.5 pl-11 text-xxs">
              {showOrganization ? (
                <>
                  <span className="text-muted-foreground">{t("Organization")}</span>
                  <span className="truncate text-foreground">{organizationName}</span>
                </>
              ) : null}
              {showDepartment ? (
                <>
                  <span className="text-muted-foreground">{t("Department")}</span>
                  <span className="truncate text-foreground">{departmentName}</span>
                </>
              ) : null}
              <span className="text-muted-foreground">{t("Role")}</span>
              <span className="truncate text-foreground">{displayRole}</span>
              <span className="text-muted-foreground">{t("Release")}</span>
              <span className="truncate text-foreground">{visibleVersion}</span>
            </div>
          </div>
          <div>
            {can("view_admin_page") && (
              <div>
                <HeaderMenuItemButton
                  onClick={() => {
                    navigate("/admin");
                  }}
                >
                  <span
                    data-testid="menu_admin_page_button"
                    id="menu_admin_page_button"
                  >
                    {t("Admin Page")}
                  </span>
                </HeaderMenuItemButton>
              </div>
            )}
            {role === "root" && (
              <div>
                <HeaderMenuItemButton
                  onClick={() => {
                    navigate("/access-control");
                  }}
                >
                  <span
                    data-testid="menu_access_control_button"
                    id="menu_access_control_button"
                  >
                    {t("Access Control")}
                  </span>
                </HeaderMenuItemButton>
              </div>
            )}
            {(normalizedRole === "root" || normalizedRole === "super_admin" || normalizedRole === "department_admin") && (
              <div>
                <HeaderMenuItemButton
                  onClick={() => {
                    navigate("/cost-limits");
                  }}
                >
                  <span
                    data-testid="menu_cost_limits_button"
                    id="menu_cost_limits_button"
                  >
                    {t("Cost Limits")}
                  </span>
                </HeaderMenuItemButton>
              </div>
            )}

          </div>

          

          <div className="flex items-center justify-between px-4 py-[6.5px] text-sm">
            <span className="">{t("Theme")}</span>
            <div className="relative top-[1px] float-right">
              <ThemeButtons />
            </div>
          </div>
          <div className="flex items-center justify-between px-4 py-[6.5px] text-sm">
            <span>{t("Preferred Language")}</span>
            <Select value={selectedLanguage} onValueChange={handleLanguageChange}>
              <SelectTrigger className="h-8 w-[180px] px-2 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="max-h-56 overflow-y-auto">
                {languageOptions.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          
            <div>
              <HeaderMenuItemButton onClick={handleLogout} icon="log-out">
                {t("Sign out")}
              </HeaderMenuItemButton>
            </div>
        
        </div>
      </HeaderMenuItems>
    </HeaderMenu>
  );
};
