import { CustomNavigate } from "@/customization/components/custom-navigate";
import { goToShell } from "@/customization/utils/shell-url";
import useAuthStore from "@/stores/authStore";

export const ProtectedLoginRoute = ({ children }) => {
  const autoLogin = useAuthStore((state) => state.autoLogin);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);

  if (autoLogin === true || isAuthenticated) {
    const urlParams = new URLSearchParams(window.location.search);
    const redirectPath = urlParams.get("redirect");

    if (redirectPath) {
      return <CustomNavigate to={redirectPath} replace />;
    }
    return <CustomNavigate to="/home" replace />;
  }

  // NOT SIGNED IN, AND THERE IS NOTHING HERE TO SIGN IN WITH.
  //
  // /login used to render AgentCore's own form. Login moved to the control
  // plane, so that form can no longer authenticate anybody -- someone who
  // types this URL, or follows an old bookmark, must be sent to the shell
  // rather than shown a page that fails on submit.
  //
  // `children` is never rendered now. The route is kept so the URL resolves
  // and redirects instead of 404ing, which is what an old link deserves.
  goToShell(new URLSearchParams(window.location.search).get("redirect") ?? undefined);
  return null;
};
