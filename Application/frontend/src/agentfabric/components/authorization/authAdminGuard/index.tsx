import useAuthStore from "@/stores/authStore";
import { CustomNavigate } from "@/customization/components/custom-navigate";
import { LoadingPage } from "@/pages/LoadingPage";

export const ProtectedAdminRoute = ({
  children,
}: {
  children: JSX.Element;
}) => {
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const isAuthHydrated = useAuthStore((state) => state.isAuthHydrated);
  const permissions = useAuthStore((state) => state.permissions);

  // 1️⃣ Wait until auth is resolved
  if (!isAuthenticated) {
    return <LoadingPage />;
  }

  // 1️⃣b ...AND until we know what this person may do.
  //
  // `isAuthenticated` is seeded synchronously from the readable marker cookie,
  // so it is already true on the first render of a refreshed page -- while
  // `permissions` is still the empty array it was initialised with, because
  // only the whoami response fills it.
  //
  // Without this wait, step 3 read "no permissions" as "not an admin" and
  // navigated away. That does not self-heal: the route unmounts and the URL is
  // replaced, so when the answer arrives there is nothing left to re-evaluate.
  // Refreshing on /admin, or opening it as a deep link, ejected a legitimate
  // administrator to "/" with no message -- every time, not as a rare race.
  //
  // The sibling guards render AccessDenied in this window instead, which is
  // wrong for a moment and then corrects itself. Only this one made the
  // mistake permanent.
  if (!isAuthHydrated) {
    return <LoadingPage />;
  }

  // 2️⃣ Centralized admin permission rule
  const canAccessAdmin = permissions.includes("view_admin_page");

  // 3️⃣ Block if permission missing
  if (!canAccessAdmin) {
    return <CustomNavigate to="/" replace />;
  }

  // 4️⃣ Allowed
  return children;
};

