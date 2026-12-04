from typing import List, Annotated
from fastapi import HTTPException, status, Depends
from agentcore.services.auth.utils import get_current_active_user
from functools import wraps
from fastapi import Depends
from agentcore.services.database.models.user.model import User

class PermissionChecker:
    def __init__(self, required_permissions: list[str], all_required: bool = True):
        self.required_permissions = required_permissions
        self.all_required = all_required

    async def __call__(
        self,
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        print("Checking permissions for user:", current_user.username)
        if not current_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
            )
        print("User role:", current_user.role)
        # DECO-03 · THE SECOND SWITCH POINT, and the one that matters most.
        #
        # PermissionChecker is the guard on most routes, and it called the
        # CACHE METHOD directly rather than the module-level resolver. So
        # wiring shadow mode into `get_permissions_for_role` alone -- which
        # is what the spec's "the switch point is get_permissions_for_role"
        # would produce -- would have left the primary guard path entirely
        # unshadowed, and Gate G1's counter would have read zero because
        # nothing was comparing.
        #
        # This WAS an `if permission_cache: <local import> else: <same call>`.
        # Two faults that cancelled into one 500 on every guarded route:
        # `permission_cache` was imported by value at module scope, so it was
        # bound to None once and never saw permissions.py assign the real
        # service -- the else branch always ran; and the local import in the
        # if branch made the name function-local, so that else branch raised
        # UnboundLocalError. Both branches called the same resolver anyway.
        # The import stays local so a monkeypatched permissions module is
        # still honoured.
        from agentcore.services.auth.permissions import get_permissions_for_role

        user_permissions = await get_permissions_for_role(current_user.role)

        # Backward compatibility: legacy guards may still check "view_files_tab"
        # while roles now store "view_assets_files_tab".
        if "view_assets_files_tab" in user_permissions and "view_files_tab" not in user_permissions:
            user_permissions = [*user_permissions, "view_files_tab"]
        print("User permissions:", user_permissions)
        if self.all_required:
            has_access = all(
                perm in user_permissions for perm in self.required_permissions
            )
            error_msg = f"Missing required permissions"
        else:
            has_access = any(
                perm in user_permissions for perm in self.required_permissions
            )
            error_msg = (
                f"Requires at least one of: {self.required_permissions}"
            )
        print("Access granted:", has_access)
        if has_access is False:
            print(status.HTTP_403_FORBIDDEN, error_msg, "*****")
            raise HTTPException(
                status_code=403, 
                detail=f"Missing required permissions"
            )
        return current_user

    
    
def verify_permissions(perms: list[str], all_req: bool = True):
    def decorator(func):
        # We attach the dependency to the function metadata
        # so FastAPI still sees it, but your code stays clean.
        @wraps(func)
        async def wrapper(*args, **kwargs):
            return await func(*args, **kwargs)
        
        # Add the dependency to the route's dependency list programmatically
        if not hasattr(func, "dependencies"):
            func.dependencies = []
        func.dependencies.append(Depends(PermissionChecker(perms, all_req)))
        return wrapper
    return decorator
