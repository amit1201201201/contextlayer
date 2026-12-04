from datetime import datetime, timezone
import csv
import io
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, distinct, exists, func, or_, asc, desc, delete, update, inspect, text
from sqlalchemy.sql import column, table
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from loguru import logger
from sqlmodel.sql.expression import SelectOfScalar

from agentcore.services.auth.dept_admin import grant_department_admin
from agentcore.api.schemas import UsersResponse, UserReadWithPermissions
from agentcore.api.utils import CurrentActiveUser, DbSession
from agentcore.services.auth.decorators import PermissionChecker
from agentcore.services.auth.permissions import get_permissions_for_role, normalize_role, permission_cache
from agentcore.services.auth.utils import get_password_hash, verify_password
from agentcore.services.cache.user_cache import UserCacheService
from agentcore.services.database.models.agent_api_key.model import AgentApiKey
from agentcore.services.database.models.agent_bundle.model import AgentBundle
from agentcore.services.database.models.agent_edit_lock.model import AgentEditLock
from agentcore.services.database.models.agent_publish_recipient.model import AgentPublishRecipient
from agentcore.services.database.models.agent_registry.model import AgentRegistry, AgentRegistryRating
from agentcore.services.database.models.approval_request.model import ApprovalRequest
from agentcore.services.database.models.department.model import Department
from agentcore.services.database.models.file.model import File
from agentcore.services.database.models.organization.model import Organization
from agentcore.services.database.models.project.model import Project
from agentcore.services.database.models.role.model import Role
from agentcore.services.database.models.user.crud import get_user_by_id, update_user
from agentcore.services.database.models.user.model import User, UserCreate, UserRead, UserUpdate
from agentcore.services.database.models.user_department_membership.model import UserDepartmentMembership
from agentcore.services.database.models.user_organization_membership.model import UserOrganizationMembership
from agentcore.services.deps import get_settings_service
from agentcore.services.notifications import send_user_notification_email
from agentcore.services.observability import (
    LangfuseProvisioningError,
    get_langfuse_provisioning_service,
)

router = APIRouter(tags=["Users"], prefix="/users")

ACTIVE_ORG_STATUSES = {"accepted", "active"}
ACTIVE_DEPT_STATUS = "active"
NON_ASSIGNABLE_ROLES = {"consumer"}
ORG_SCOPED_NON_DEPARTMENT_ROLES = {"leader_executive"}


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_identity(value: str | None) -> str | None:
    stripped = _strip_or_none(value)
    if not stripped:
        return None
    return stripped.lower() if "@" in stripped else stripped


def _normalize_name_key(value: str | None) -> str | None:
    stripped = _strip_or_none(value)
    if not stripped:
        return None
    return stripped.lower()


async def _find_organization_by_normalized_name(
    session: DbSession,
    organization_name: str | None,
) -> Organization | None:
    normalized_name = _normalize_name_key(organization_name)
    if not normalized_name:
        return None
    return (
        await session.exec(
            select(Organization).where(
                func.lower(func.trim(Organization.name)) == normalized_name,
            )
        )
    ).first()


async def _resolve_user_organization_name(
    session: DbSession,
    user_id: UUID,
) -> str | None:
    org = (
        await session.exec(
            select(Organization)
            .join(
                UserOrganizationMembership,
                UserOrganizationMembership.org_id == Organization.id,
            )
            .where(
                UserOrganizationMembership.user_id == user_id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
            .order_by(UserOrganizationMembership.updated_at.desc())
        )
    ).first()
    return _strip_or_none(org.name) if org else None


async def _find_department_by_normalized_name(
    session: DbSession,
    *,
    org_id: UUID,
    department_name: str | None,
) -> Department | None:
    normalized_name = _normalize_name_key(department_name)
    if not normalized_name:
        return None
    return (
        await session.exec(
            select(Department).where(
                Department.org_id == org_id,
                func.lower(func.trim(Department.name)) == normalized_name,
            )
        )
    ).first()


def _ensure_department_name_differs_from_org(
    *,
    department_name: str | None,
    organization_name: str | None,
) -> None:
    department_key = _normalize_name_key(department_name)
    organization_key = _normalize_name_key(organization_name)
    if department_key and organization_key and department_key == organization_key:
        raise HTTPException(
            status_code=400,
            detail="Department name cannot be the same as the organization name.",
        )


def _format_notification_email_status(
    response: Response,
    *,
    sent: bool,
    detail: str | None = None,
) -> None:
    response.headers["X-MiCore-Notification-Email-Status"] = "sent" if sent else "not_sent"
    if sent:
        return
    response.headers["X-MiCore-Warning-Title"] = "Email not sent"
    response.headers["X-MiCore-Warning"] = (
        detail
        or "Notification email could not be sent."
    )


def _notification_recipient_for_user(target_user: User) -> str | None:
    email = _normalize_identity(getattr(target_user, "email", None))
    if email:
        return email
    username = _normalize_identity(getattr(target_user, "username", None))
    if username and "@" in username:
        return username
    return None


def _display_name_for_user(target_user: User) -> str:
    return (
        _strip_or_none(getattr(target_user, "display_name", None))
        or _strip_or_none(getattr(target_user, "username", None))
        or "User"
    )


def _friendly_role_name(role_name: str | None) -> str:
    normalized = normalize_role(role_name or "")
    return normalized.replace("_", " ").title() if normalized else "-"


def _build_add_user_email_details(target_user: User) -> list[str]:
    details = [
        f"Username: {target_user.username}",
        f"Role: {_friendly_role_name(target_user.role)}",
        f"Status: {'Active' if target_user.is_active else 'Inactive'}",
    ]
    if target_user.department_name:
        details.append(f"Department: {target_user.department_name}")
    return details


def _build_update_user_email_details(
    *,
    previous_values: dict[str, str | bool | None],
    current_user: User,
    requested_updates: dict,
) -> list[str]:
    field_labels = {
        "username": "Username",
        "email": "Email",
        "display_name": "Display name",
        "role": "Role",
        "is_active": "Status",
        "department_name": "Department",
        "department_id": "Department",
        "department_admin_email": "Department admin email",
        "organization_name": "Organization",
        "organization_description": "Organization description",
        "country": "Country",
    }
    details: list[str] = []
    seen_labels: set[str] = set()

    for key in requested_updates:
        if key == "password":
            continue
        label = field_labels.get(key)
        if not label or label in seen_labels:
            continue
        seen_labels.add(label)

        if key == "role":
            before_value = _friendly_role_name(previous_values.get("role"))
            after_value = _friendly_role_name(current_user.role)
        elif key == "is_active":
            before_value = "Active" if previous_values.get("is_active") else "Inactive"
            after_value = "Active" if current_user.is_active else "Inactive"
        elif key in {"department_name", "department_id"}:
            before_value = str(previous_values.get("department_name") or "-")
            after_value = str(current_user.department_name or "-")
        elif key == "organization_name":
            before_value = str(previous_values.get("organization_name") or "-")
            after_value = str(requested_updates.get("organization_name") or previous_values.get("organization_name") or "-")
        else:
            before_value = str(previous_values.get(key) or "-")
            after_value = str(getattr(current_user, key, None) or requested_updates.get(key) or "-")

        details.append(f"{label}: {before_value} -> {after_value}")

    return details or ["Profile information updated."]


async def _resolve_existing_user_for_create(
    session: DbSession,
    *,
    username: str,
    email: str | None,
) -> User | None:
    identity_candidates = {username.lower()}
    if email:
        identity_candidates.add(email.lower())
    elif "@" in username:
        identity_candidates.add(username.lower())

    existing = (
        await session.exec(
            select(User).where(
                User.deleted_at.is_(None),
                or_(
                    func.lower(User.username).in_(list(identity_candidates)),
                    func.lower(func.coalesce(User.email, "")).in_(list(identity_candidates)),
                ),
            )
        )
    ).all()
    if existing:
        existing.sort(
            key=lambda user: (
                1 if normalize_role(getattr(user, "role", "consumer")) != "consumer" else 0,
                getattr(user, "updated_at", None) or getattr(user, "create_at", None),
            ),
            reverse=True,
        )
        return existing[0]

    # If admin provided a local-part username (e.g. "deptadmin2"), try reusing
    # a single existing consumer identity like "deptadmin2@company.com".
    if "@" not in username:
        local_part = username.lower()
        consumer_candidates = (
            await session.exec(
                select(User).where(
                    User.deleted_at.is_(None),
                    func.lower(User.role) == "consumer",
                )
            )
        ).all()
        local_part_matches = []
        for candidate in consumer_candidates:
            username_local = (candidate.username or "").strip().lower().split("@", 1)[0]
            email_local = (candidate.email or "").strip().lower().split("@", 1)[0]
            if local_part and (username_local == local_part or email_local == local_part):
                local_part_matches.append(candidate)
        if len(local_part_matches) == 1:
            return local_part_matches[0]

    # Fallback: look for a soft-deleted user with the same username so the
    # caller can reactivate it instead of failing on a unique-constraint error.
    soft_deleted = (
        await session.exec(
            select(User).where(
                User.deleted_at.is_not(None),
                func.lower(User.username) == username.lower(),
            )
        )
    ).first()
    if soft_deleted:
        return soft_deleted

    return None


async def _assignable_roles_for_creator(session: DbSession, creator_role: str) -> list[str]:
    role_rows = (
        await session.exec(
            # WAS `is_active.is_(True)`, true of every row and so filtering
            # nothing. platform_roles has no such column; the filter that
            # matters here is the product.
            select(Role).where(Role.app == "agentcore").order_by(Role.name)
        )
    ).all()
    global_role_names = [normalize_role(role.name) for role in role_rows]

    if creator_role == "root":
        return [role for role in global_role_names if role == "super_admin"]

    if creator_role == "super_admin":
        return [
            role
            for role in global_role_names
            if role not in {"root", "super_admin", *NON_ASSIGNABLE_ROLES}
        ]

    if creator_role == "department_admin":
        return [
            role
            for role in global_role_names
            if role not in {"root", "super_admin", "department_admin", *NON_ASSIGNABLE_ROLES, *ORG_SCOPED_NON_DEPARTMENT_ROLES}
        ]

    return []


#: Roles whose scope IS the organisation. Everyone else, placed in a
#: department, takes the baseline at the org root and their real role at the
#: department -- see `org_membership_role` in `add_user`.
_ORG_LEVEL_ROLES = frozenset({"root", "super_admin", "leader_executive"})


async def _get_role_entity(session: DbSession, role_name: str) -> Role:
    normalized = normalize_role(role_name)
    role = (await session.exec(select(Role).where(
        Role.name == normalized, Role.app == "agentcore"))).first()
    if not role:
        raise HTTPException(status_code=400, detail=f"Role '{normalized}' is not configured.")
    return role


async def _get_admin_org_ids(session: DbSession, current_user: User) -> set[UUID]:
    if normalize_role(current_user.role) == "root":
        return set((await session.exec(select(Organization.id))).all())
    rows = (
        await session.exec(
            select(UserOrganizationMembership.org_id).where(
                UserOrganizationMembership.user_id == current_user.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )
    ).all()
    return set(rows)


async def _get_admin_department_ids(session: DbSession, current_user: User) -> set[UUID]:
    rows = (
        await session.exec(
            select(UserDepartmentMembership.department_id).where(
                UserDepartmentMembership.user_id == current_user.id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
        )
    ).all()
    return set(rows)


async def _active_memberships_for_user(
    session: DbSession,
    *,
    user_id: UUID,
    org_id: UUID | None = None,
) -> list[UserDepartmentMembership]:
    stmt = select(UserDepartmentMembership).where(
        UserDepartmentMembership.user_id == user_id,
        UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
    )
    if org_id is not None:
        stmt = stmt.where(UserDepartmentMembership.org_id == org_id)
    return (await session.exec(stmt)).all()


async def _require_single_department_for_admin(
    session: DbSession,
    *,
    current_user: User,
) -> UserDepartmentMembership:
    memberships = await _active_memberships_for_user(
        session,
        user_id=current_user.id,
    )
    if not memberships:
        raise HTTPException(status_code=400, detail="Department admin is missing membership mapping.")
    if len(memberships) > 1:
        raise HTTPException(
            status_code=400,
            detail=(
                "Department admin must be mapped to exactly one active department. "
                "Please contact super admin to clean duplicate department mappings."
            ),
        )
    return memberships[0]


async def _reject_cross_department_duplicate_for_dept_admin(
    session: DbSession,
    *,
    target_user: User,
    target_org_id: UUID,
    target_department_id: UUID,
) -> None:
    memberships = await _active_memberships_for_user(
        session,
        user_id=target_user.id,
        org_id=target_org_id,
    )
    for membership in memberships:
        if membership.department_id == target_department_id:
            return
        existing_department = await session.get(Department, membership.department_id)
        existing_dept_name = existing_department.name if existing_department else str(membership.department_id)
        raise HTTPException(
            status_code=400,
            detail=f"User is already added in department '{existing_dept_name}'.",
        )


async def _build_existing_user_conflict_detail(
    session: DbSession,
    *,
    target_user: User,
) -> str:
    identity = _strip_or_none(target_user.username) or _strip_or_none(target_user.email) or "This user"

    membership_rows = (
        await session.exec(
            select(Organization.name, Department.name)
            .join(
                UserOrganizationMembership,
                UserOrganizationMembership.org_id == Organization.id,
            )
            .join(
                UserDepartmentMembership,
                and_(
                    UserDepartmentMembership.user_id == UserOrganizationMembership.user_id,
                    UserDepartmentMembership.org_id == UserOrganizationMembership.org_id,
                ),
                isouter=True,
            )
            .join(Department, Department.id == UserDepartmentMembership.department_id, isouter=True)
            .where(
                UserOrganizationMembership.user_id == target_user.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )
    ).all()

    memberships: list[str] = []
    seen: set[tuple[str, str]] = set()
    for org_name, dept_name in membership_rows:
        org_value = _strip_or_none(org_name) or "-"
        dept_value = _strip_or_none(dept_name) or "-"
        key = (org_value, dept_value)
        if key in seen:
            continue
        seen.add(key)
        memberships.append(f"Organization: {org_value}, Department: {dept_value}")

    if not memberships:
        org_value = _strip_or_none(getattr(target_user, "organization_name", None)) or "-"
        dept_value = _strip_or_none(getattr(target_user, "department_name", None)) or "-"
        memberships.append(f"Organization: {org_value}, Department: {dept_value}")

    return f"Username '{identity}' already exists. " + " | ".join(memberships)


async def _resolve_creator_org(
    session: DbSession,
    current_user: User,
    organization_name: str | None,
) -> UUID:
    org_ids = await _get_admin_org_ids(session, current_user)
    if not org_ids:
        raise HTTPException(status_code=400, detail="Creator has no organization membership.")

    if len(org_ids) == 1 and not organization_name:
        return next(iter(org_ids))

    if not organization_name:
        raise HTTPException(status_code=400, detail="Organization name is required.")

    normalized_name = _normalize_name_key(organization_name)
    org = (
        await session.exec(
            select(Organization).where(
                Organization.id.in_(list(org_ids)),
                func.lower(func.trim(Organization.name)) == normalized_name,
            )
        )
    ).first()
    if not org:
        raise HTTPException(status_code=400, detail="Invalid organization name.")
    return org.id


async def _ensure_org_membership(
    session: DbSession,
    *,
    user_id: UUID,
    org_id: UUID,
    role_id: UUID,
    actor_user_id: UUID,
) -> None:
    existing = (
        await session.exec(
            select(UserOrganizationMembership).where(
                UserOrganizationMembership.user_id == user_id,
                UserOrganizationMembership.org_id == org_id,
            )
        )
    ).first()
    if existing:
        existing.role_id = role_id
        existing.status = "active"
        existing.updated_at = datetime.now(timezone.utc)
        existing.accepted_at = existing.accepted_at or datetime.now(timezone.utc)
        session.add(existing)
        return

    session.add(
        UserOrganizationMembership(
            user_id=user_id,
            org_id=org_id,
            status="active",
            role_id=role_id,
            invited_by=actor_user_id,
            accepted_at=datetime.now(timezone.utc),
        )
    )


async def _mirror_member_into_helix(
    session,
    *,
    user,
    department,
    org_id,
    agentcore_role: str,
    products,
    actor_id,
) -> None:
    """"Add this person in Context Helix too" -- the member half of the tick.

    The department and the Helix workspace are ONE `platform_org_units` row,
    so this mints a second ROLE BINDING at the same scope and never a second
    unit. A developer becomes a creator; a business user becomes nothing --
    it has no Helix twin, see `HELIX_MEMBER_ROLE` for why that pairing was
    removed rather than guessed at.

    Create-only, like the admin twin: revoking either side later stays a
    per-product act and is never mirrored.
    """
    if "helix" not in (products or []) or department is None:
        return
    from agentcore.services.auth.dept_admin import grant_helix_member

    await grant_helix_member(
        session,
        org_id=org_id,
        scope_path=department.scope_path,
        scope_id=department.id,
        person_id=getattr(user, "platform_person_id", None),
        agentcore_role=agentcore_role,
        email=getattr(user, "email", None) or user.username,
        display_name=getattr(user, "display_name", None),
        actor_id=actor_id,
    )


async def _ensure_department_membership(
    session: DbSession,
    *,
    user_id: UUID,
    org_id: UUID,
    department_id: UUID,
    role_id: UUID,
    actor_user_id: UUID,
) -> None:
    existing = (
        await session.exec(
            select(UserDepartmentMembership).where(
                UserDepartmentMembership.user_id == user_id,
                UserDepartmentMembership.org_id == org_id,
                UserDepartmentMembership.department_id == department_id,
            )
        )
    ).first()
    if existing:
        existing.role_id = role_id
        existing.status = ACTIVE_DEPT_STATUS
        existing.updated_at = datetime.now(timezone.utc)
        existing.assigned_at = existing.assigned_at or datetime.now(timezone.utc)
        session.add(existing)
        return

    session.add(
        UserDepartmentMembership(
            user_id=user_id,
            org_id=org_id,
            department_id=department_id,
            status=ACTIVE_DEPT_STATUS,
            role_id=role_id,
            assigned_by=actor_user_id,
            assigned_at=datetime.now(timezone.utc),
        )
    )




async def _visible_user_ids_for_admin(session: DbSession, current_user: User) -> set[UUID]:
    role = normalize_role(current_user.role)
    if role == "root":
        return set((await session.exec(select(User.id).where(User.id != current_user.id))).all())

    if role == "super_admin":
        org_ids = await _get_admin_org_ids(session, current_user)
        if not org_ids:
            return set()
        rows = (
            await session.exec(
                select(distinct(UserOrganizationMembership.user_id)).where(
                    UserOrganizationMembership.org_id.in_(list(org_ids)),
                    UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                )
            )
        ).all()
        return set(rows) - {current_user.id}

    if role == "department_admin":
        dept_ids = await _get_admin_department_ids(session, current_user)
        if not dept_ids:
            return set()
        rows = (
            await session.exec(
                select(distinct(UserDepartmentMembership.user_id)).where(
                    UserDepartmentMembership.department_id.in_(list(dept_ids)),
                    UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                )
            )
        ).all()
        return set(rows) - {current_user.id}

    return set()


async def _is_target_visible_to_admin(
    session: DbSession,
    *,
    current_user: User,
    target_user_id: UUID,
) -> bool:
    role = normalize_role(current_user.role)
    if role == "root":
        return target_user_id != current_user.id

    if role == "super_admin":
        org_ids = await _get_admin_org_ids(session, current_user)
        if not org_ids:
            return False
        return bool(
            (
                await session.exec(
                    select(exists().where(
                        UserOrganizationMembership.user_id == target_user_id,
                        UserOrganizationMembership.org_id.in_(list(org_ids)),
                        UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                    ))
                )
            ).one()
        )

    if role == "department_admin":
        dept_ids = await _get_admin_department_ids(session, current_user)
        if not dept_ids:
            return False
        return bool(
            (
                await session.exec(
                    select(exists().where(
                        UserDepartmentMembership.user_id == target_user_id,
                        UserDepartmentMembership.department_id.in_(list(dept_ids)),
                        UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                    ))
                )
            ).one()
        )

    return False


async def _target_belongs_to_department(session: DbSession, target_user: User) -> bool:
    """True if the user already has an active membership in any department.

    Used to block promoting an existing department member to department_admin —
    they were created under another admin, and promotion would leave them with
    the role but no department to admin (control panel etc. show nothing).
    """
    return bool(
        (
            await session.exec(
                select(exists().where(
                    UserDepartmentMembership.user_id == target_user.id,
                    UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                ))
            )
        ).one()
    )


async def _target_has_managed_users(session: DbSession, target_user: User) -> bool:
    role = normalize_role(target_user.role)

    if role == "super_admin":
        org_ids = await _get_admin_org_ids(session, target_user)
        if not org_ids:
            return False
        return bool(
            (
                await session.exec(
                    select(exists().where(
                        UserOrganizationMembership.org_id.in_(list(org_ids)),
                        UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                        UserOrganizationMembership.user_id != target_user.id,
                    ))
                )
            ).one()
        )

    if role == "department_admin":
        dept_ids = await _get_admin_department_ids(session, target_user)
        if not dept_ids:
            return False
        return bool(
            (
                await session.exec(
                    select(exists().where(
                        UserDepartmentMembership.department_id.in_(list(dept_ids)),
                        UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                        UserDepartmentMembership.user_id != target_user.id,
                    ))
                )
            ).one()
        )

    return False


async def _ensure_langfuse_org_admin_binding(
    session: DbSession,
    *,
    org: Organization,
    actor: User,
) -> None:
    """Idempotently provision the Langfuse org + admin project for an MiCore org.

    Safe to call from any code path that creates or reuses an Organization
    (add_user, patch_user, etc.). The underlying service short-circuits if a
    binding already exists, so repeated calls are no-ops.
    """
    try:
        provisioning_service = get_langfuse_provisioning_service()
        if provisioning_service.enabled:
            await provisioning_service.provision_org_admin_project(
                session,
                org=org,
                actor=actor,
            )
    except LangfuseProvisioningError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Langfuse provisioning failed; organization change rolled back: {exc}",
        ) from exc


def _ltree_label(value: str) -> str:
    """One ltree label: letters, digits and underscore only.

    ltree accepts nothing else, so every other character becomes an underscore.
    Used for both the organisation segment and the unit key so the path this
    writes matches the one platform migration 0025 and the control plane's own
    `POST /orgs/{id}/workspaces` produce.
    """
    out = "".join(ch if (ch.isalnum() or ch == "_") else "_"
                  for ch in (value or "").strip().lower())
    return out or "unit"


async def _ensure_langfuse_department_binding(
    session: DbSession,
    *,
    org: Organization,
    department: Department,
    actor: User,
) -> None:
    """Idempotently provision the Langfuse project for an MiCore department.

    Safe to call from any code path that creates or reuses a Department.
    """
    try:
        provisioning_service = get_langfuse_provisioning_service()
        if provisioning_service.enabled:
            await provisioning_service.provision_department_project(
                session,
                org=org,
                department=department,
                actor=actor,
            )
    except LangfuseProvisioningError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Langfuse provisioning failed; department change rolled back: {exc}",
        ) from exc


@router.post("/", response_model=UserRead, status_code=201)
async def add_user(
    user: UserCreate,
    response: Response,
    session: DbSession,
    current_user: User = Depends(PermissionChecker(["view_admin_page"])),
) -> User:
    """Add a new user to the database and stitch org/dept memberships by creator role."""
    try:
        username = _normalize_identity(user.username)
        if not username:
            raise HTTPException(status_code=400, detail="Username cannot be empty.")

        email = _normalize_identity(user.email)
        display_name = _strip_or_none(user.display_name)
        department_name = _strip_or_none(user.department_name)
        organization_name = _strip_or_none(user.organization_name)
        organization_description = _strip_or_none(user.organization_description)
        country = _strip_or_none(user.country)
        creator_role = normalize_role(getattr(current_user, "role", "developer"))
        target_role = normalize_role(user.role)
        assignable_roles = await _assignable_roles_for_creator(session, creator_role)

        from agentcore.api.user_removal import refuse_if_switched_off

        await refuse_if_switched_off(session, current_user, email or username)
        existing_user = await _resolve_existing_user_for_create(
            session,
            username=username,
            email=email,
        )
        is_reusing_soft_deleted = bool(
            existing_user and existing_user.deleted_at is not None
        )
        is_reusing_consumer = bool(
            existing_user
            and not is_reusing_soft_deleted
            and normalize_role(getattr(existing_user, "role", "consumer")) == "consumer"
        )
        is_reusing_same_role = bool(
            existing_user
            and not is_reusing_consumer
            and not is_reusing_soft_deleted
            and normalize_role(getattr(existing_user, "role", "consumer")) == target_role
        )
        if existing_user and not is_reusing_consumer and not is_reusing_same_role and not is_reusing_soft_deleted:
            detail = await _build_existing_user_conflict_detail(
                session,
                target_user=existing_user,
            )
            raise HTTPException(status_code=400, detail=detail)

        raw_password = user.password or secrets.token_urlsafe(32)
        if (is_reusing_consumer or is_reusing_same_role or is_reusing_soft_deleted) and existing_user:
            new_user = existing_user
            if is_reusing_soft_deleted:
                new_user.deleted_at = None
                new_user.is_active = user.is_active if user.is_active is not None else True
            new_user.display_name = display_name or new_user.display_name
            new_user.email = new_user.email or email or username
        else:
            user_payload = user.model_dump()
            user_payload["username"] = username
            user_payload["email"] = email
            user_payload["display_name"] = display_name
            user_payload["department_name"] = department_name
            user_payload["organization_name"] = organization_name
            user_payload["organization_description"] = organization_description
            user_payload["country"] = country
            user_payload["password"] = raw_password
            new_user = User.model_validate(user_payload, from_attributes=True)

        creator_email = getattr(current_user, "username", None)
        new_user.creator_email = creator_email
        new_user.creator_role = creator_role
        new_user.created_by = current_user.id
        new_user.role = target_role

        if target_role not in assignable_roles:
            raise HTTPException(status_code=403, detail="Selected role is not assignable by current user.")

        if creator_role == "root" and not organization_name:
            raise HTTPException(status_code=400, detail="Organization name is required.")

        if creator_role not in {"root", "super_admin", "department_admin"}:
            raise HTTPException(status_code=403, detail="Only admins can create users.")

        new_user.password = get_password_hash(raw_password)
        new_user.is_superuser = new_user.role in {"super_admin", "department_admin", "root"}
        new_user.is_active = (
            user.is_active
            if user.is_active is not None
            else get_settings_service().auth_settings.NEW_USER_IS_ACTIVE
        )
        session.add(new_user)
        await session.flush()
        # A NEW USER IS A PLATFORM PERSON FIRST (migration usr0001). Every membership below becomes a role binding,
        # which needs the person, and the department-admin and Helix grants below skip silently without it. Found
        # or created in the database, in this transaction: no HTTP call, and it rolls back with the user.
        if not new_user.platform_person_id:
            new_user.platform_person_id = (await session.execute(
                text("SELECT agentcore_user_person(:u)"), {"u": new_user.id})).scalar()

        role_entity = await _get_role_entity(session, target_role)

        # WHAT THE ORG MEMBERSHIP NAMES, which is not always the target role.
        #
        # Memberships are views over `platform_role_bindings`, so the org-level
        # row must name a role -- and naming the target one granted a
        # DEPARTMENT-scoped role at the whole organisation. A department admin
        # held `department_admin` at `org.pwc` as well as `org.pwc.hr`, and a
        # developer held `developer` at both; the org-level one says they hold
        # it in EVERY department.
        #
        # The test is placement, not the role name: anyone being put into a
        # department gets the baseline at the org and their real role at the
        # department. Org-level roles keep theirs, because the org root is
        # their scope rather than an artefact of this row.
        placed_in_department = bool(
            department_name
            # `department_id`, NOT only the name. A super admin creating a
            # developer or a business user supplies the department by ID --
            # `department_name` is empty on that path -- so testing the name
            # alone missed exactly the case that was reported second.
            or getattr(user, "department_id", None)
            or target_role == "department_admin"
            or creator_role == "department_admin"
        )
        org_membership_role = role_entity
        if placed_in_department and target_role not in _ORG_LEVEL_ROLES:
            org_membership_role = await _get_role_entity(session, "consumer")

        if creator_role == "root":
            # Reactivate a suspended/deleted org with the same name if one exists
            # (e.g. after a super_admin was deleted and is being recreated).
            org = await _find_organization_by_normalized_name(session, organization_name)
            if org:
                org.status = "active"
                org.owner_user_id = new_user.id
                org.description = organization_description or org.description
                org.updated_by = current_user.id
                org.updated_at = datetime.now(timezone.utc)
                session.add(org)
            else:
                org = Organization(
                    name=organization_name,
                    description=organization_description,
                    status="active",
                    owner_user_id=new_user.id,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                )
                session.add(org)
            await session.flush()
            await _ensure_org_membership(
                session,
                user_id=new_user.id,
                org_id=org.id,
                role_id=org_membership_role.id,
                actor_user_id=current_user.id,
            )
            root_role = await _get_role_entity(session, "root")
            await _ensure_org_membership(
                session,
                user_id=current_user.id,
                org_id=org.id,
                role_id=root_role.id,
                actor_user_id=current_user.id,
            )
            await _ensure_langfuse_org_admin_binding(
                session,
                org=org,
                actor=current_user,
            )

        elif creator_role == "super_admin":
            org_id = await _resolve_creator_org(session, current_user, organization_name)
            org = await session.get(Organization, org_id)
            if not org:
                raise HTTPException(status_code=400, detail="Invalid organization mapping.")
            await _ensure_org_membership(
                session,
                user_id=new_user.id,
                org_id=org_id,
                role_id=org_membership_role.id,
                actor_user_id=current_user.id,
            )

            if target_role == "department_admin":
                if not department_name:
                    raise HTTPException(status_code=400, detail="Department name is required for department admins.")
                _ensure_department_name_differs_from_org(
                    department_name=department_name,
                    organization_name=org.name if org else organization_name,
                )
                # Reactivate an archived department with the same name if one exists
                # (e.g. after a dept_admin was deleted and is being recreated).
                department = await _find_department_by_normalized_name(
                    session,
                    org_id=org_id,
                    department_name=department_name,
                )
                if department:
                    department.status = "active"
                    department.updated_by = current_user.id
                    department.updated_at = datetime.now(timezone.utc)
                    session.add(department)
                else:
                    # CREATING THE DEPARTMENT IS CREATING THE SCOPE. There is
                    # no projection step any more: `Department` maps
                    # `platform_org_units`, so this row IS the node a role
                    # binding resolves against. `kind` and `key` are NOT NULL
                    # there -- `key` is citext and unique per (org, kind), so
                    # "HR" and "H.R." collide and the database refuses rather
                    # than creating a second scope answering to one path.
                    department = Department(
                        org_id=org_id,
                        name=department_name,
                        kind="workspace",
                        key=_ltree_label(department_name),
                        scope_path=(
                            f"org.{_ltree_label(getattr(org, 'name', None) or 'org')}"
                            f".{_ltree_label(department_name)}"),
                        status="active",
                        created_by=current_user.id,
                        updated_by=current_user.id,
                    )
                    session.add(department)
                await session.flush()

                # WHO ADMINISTERS IT, AS A BINDING. `department.admin_user_id`
                # used to be set here, and it was the only record of the fact --
                # written where one product could read it and the control plane
                # could not, which is why an operator never saw a department's
                # admin in the console.
                #
                # Same transaction as the department and its scope: an admin who
                # cannot be recorded means the department is not created, rather
                # than a department nobody can administer and no error saying so.
                await grant_department_admin(
                    session,
                    org_id=org_id,
                    scope_path=department.scope_path,
                    # The scope's ID as well as its path: a binding whose
                    # scope_type is not 'org' must name scope_id, or
                    # rb_scoped_kinds_name_a_scope rejects the row.
                    scope_id=department.id,
                    person_id=getattr(new_user, "platform_person_id", None),
                    email=getattr(new_user, "email", None) or new_user.username,
                    display_name=getattr(new_user, "display_name", None),
                    actor_id=current_user.id,
                )
                # "CREATE IN BOTH PRODUCTS." The department and the Helix
                # workspace are one org-unit row; ticking the box mints the
                # SECOND role binding — helix.workspace_admin, same person,
                # same scope, same transaction. Honoured only for a Super
                # Admin creator: this branch is already super_admin-only, and
                # the explicit check keeps that true if the branch ever moves.
                if (
                    "helix" in (user.products or [])
                    and creator_role in {"root", "super_admin"}
                ):
                    from agentcore.services.auth.dept_admin import (
                        grant_helix_workspace_admin)

                    await grant_helix_workspace_admin(
                        session,
                        org_id=org_id,
                        scope_path=department.scope_path,
                        scope_id=department.id,
                        person_id=getattr(new_user, "platform_person_id", None),
                        email=getattr(new_user, "email", None) or new_user.username,
                        display_name=getattr(new_user, "display_name", None),
                        actor_id=current_user.id,
                    )
                new_user.department_name = department.name
                new_user.department_admin_email = None
                await _ensure_department_membership(
                    session,
                    user_id=new_user.id,
                    org_id=org_id,
                    department_id=department.id,
                    role_id=role_entity.id,
                    actor_user_id=current_user.id,
                )
                await _ensure_langfuse_department_binding(
                    session,
                    org=org,
                    department=department,
                    actor=current_user,
                )
            else:
                if target_role in ORG_SCOPED_NON_DEPARTMENT_ROLES:
                    new_user.department_admin_email = None
                    new_user.department_name = None
                elif target_role in {"developer", "business_user"}:
                    if not user.department_id:
                        raise HTTPException(status_code=400, detail="Department is required.")
                    department = (
                        await session.exec(
                            select(Department).where(
                                Department.id == user.department_id,
                                Department.org_id == org_id,
                                Department.status == "active",
                            )
                        )
                    ).first()
                    if not department:
                        raise HTTPException(status_code=400, detail="Invalid department.")
                    # `department.admin_user_id` was dropped; the admin is a
                    # binding at the department's scope now. Reading the
                    # attribute raises AttributeError.
                    from agentcore.services.auth.dept_admin import (
                        resolve as _resolve_dept_admin)

                    _admin_id = await _resolve_dept_admin(department)
                    dept_admin = (await session.get(User, _admin_id)
                                  if _admin_id else None)
                    new_user.department_admin_email = dept_admin.username if dept_admin else None
                    new_user.department_name = department.name
                    await _ensure_department_membership(
                        session,
                        user_id=new_user.id,
                        org_id=org_id,
                        department_id=department.id,
                        role_id=role_entity.id,
                        actor_user_id=current_user.id,
                    )
                    await _mirror_member_into_helix(
                        session,
                        user=new_user,
                        department=department,
                        org_id=org_id,
                        agentcore_role=target_role,
                        products=user.products,
                        actor_id=current_user.id,
                    )
                else:
                    raise HTTPException(status_code=400, detail="Invalid target role for super admin.")

        elif creator_role == "department_admin":
            creator_membership = await _require_single_department_for_admin(
                session,
                current_user=current_user,
            )
            department = await session.get(Department, creator_membership.department_id)
            if existing_user:
                await _reject_cross_department_duplicate_for_dept_admin(
                    session,
                    target_user=existing_user,
                    target_org_id=creator_membership.org_id,
                    target_department_id=creator_membership.department_id,
                )
            new_user.department_admin_email = current_user.username
            new_user.department_name = department.name if department else None
            await _ensure_org_membership(
                session,
                user_id=new_user.id,
                org_id=creator_membership.org_id,
                role_id=org_membership_role.id,
                actor_user_id=current_user.id,
            )
            await _ensure_department_membership(
                session,
                user_id=new_user.id,
                org_id=creator_membership.org_id,
                department_id=creator_membership.department_id,
                role_id=role_entity.id,
                actor_user_id=current_user.id,
            )
            await _mirror_member_into_helix(
                session,
                user=new_user,
                department=department,
                org_id=creator_membership.org_id,
                agentcore_role=target_role,
                products=user.products,
                actor_id=current_user.id,
            )

        session.add(new_user)
        await session.commit()
        await session.refresh(new_user)
        resolved_org_name = await _resolve_user_organization_name(session, new_user.id)
        settings = get_settings_service().settings
        email_sent, email_detail = await send_user_notification_email(
            settings=settings,
            recipient_email=_notification_recipient_for_user(new_user),
            recipient_name=_display_name_for_user(new_user),
            subject="Your MiCore account has been created",
            headline="Your MiCore account is ready",
            intro_text="Your account has been created or reactivated in MiCore.",
            summary_text="You are receiving this email because an administrator created or updated your access.",
            actor_name=_display_name_for_user(current_user),
            changed_fields=_build_add_user_email_details(new_user),
            organization_name=resolved_org_name or organization_name,
            department_name=new_user.department_name,
        )
        _format_notification_email_status(
            response,
            sent=email_sent,
            detail=email_detail,
        )

    except HTTPException:
        await session.rollback()
        raise
    except IntegrityError as e:
        await session.rollback()
        error_msg = str(e.orig) if hasattr(e, "orig") else str(e)
        # ONLY A DUPLICATE IS "ALREADY EXISTS", judged on its constraint and first line. The whole message used to
        # be searched, CONTEXT lines included -- which name functions and views such as
        # agentcore_user_organization_membership -- so an unrelated failure came back as "An organization with this
        # name already exists", and the Admin page then went looking for a user that was never there.
        orig = getattr(e, "orig", None)
        duplicate = getattr(orig, "sqlstate", None) == "23505"
        key = " ".join((getattr(getattr(orig, "diag", None), "constraint_name", None) or "",
                        (error_msg.strip().splitlines() or [""])[0])).lower()
        if duplicate and "username" in key:
            detail = "This username is unavailable."
        elif duplicate and "email" in key:
            detail = "This email is already in use."
        elif duplicate and "organization" in key:
            detail = "An organization with this name already exists."
        elif duplicate and "department" in key:
            detail = "A department with this name already exists in the organization."
        else:
            # NAME WHAT CONFLICTED. This branch used to say only "Could not
            # create user due to a data conflict", which names no column, no
            # constraint and no table -- so the one failure it is left to
            # explain is the one nothing above anticipated, and the reader is
            # told nothing at all. Finding the `data_class` NOT NULL violation
            # behind this message took a database replay of the whole write
            # sequence, because the message ruled nothing in or out.
            #
            # ONLY THE FIRST LINE. PostgreSQL puts the constraint and column
            # there and the offending VALUES in the DETAIL line beneath it;
            # echoing the detail back to a browser would leak the row.
            first = error_msg.strip().splitlines()[0][:200] if error_msg else ""
            detail = (f"Could not create user due to a data conflict: {first}"
                      if first else "Could not create user due to a data conflict.")
        raise HTTPException(status_code=400, detail=detail) from e
    except Exception as e:
        await session.rollback()
        raise HTTPException(status_code=500, detail=str(e)) from e

    # DECO-04 / Gate G2 · dual-write. Default USERS_CREATE_VIA_CONTROL_PLANE=
    # false, in which case this returns immediately and nothing changes.
    #
    # AFTER the commit, deliberately. Inside the transaction it would make the
    # control plane a hard dependency of creating a user -- control plane down,
    # nobody onboarded -- which is an availability regression in a live
    # product. A failure leaves platform_person_id NULL, and that is precisely
    # what the reconciliation job selects, so nothing is lost and there is no
    # outbox to drain.
    from agentcore.services.auth.user_sync import sync_new_user

    person_id = await sync_new_user(new_user)
    if person_id:
        new_user.platform_person_id = person_id
        session.add(new_user)
        await session.commit()
        await session.refresh(new_user)

    return new_user


@router.get("/assignable-roles", response_model=list[str])
async def list_assignable_roles(
    session: DbSession,
    current_user: User = Depends(PermissionChecker(["view_admin_page"])),
) -> list[str]:
    creator_role = normalize_role(getattr(current_user, "role", "developer"))
    return await _assignable_roles_for_creator(session, creator_role)


@router.get("/departments")
async def list_visible_departments(
    session: DbSession,
    current_user: User = Depends(PermissionChecker(["view_admin_page"])),
) -> list[dict]:
    current_role = normalize_role(current_user.role)
    if current_role == "root":
        depts = (await session.exec(select(Department).order_by(Department.name.asc()))).all()
    elif current_role == "super_admin":
        org_ids = await _get_admin_org_ids(session, current_user)
        if not org_ids:
            return []
        depts = (
            await session.exec(
                select(Department)
                .where(
                    Department.org_id.in_(list(org_ids)),
                    Department.status == "active",
                )
                .order_by(Department.name.asc())
            )
        ).all()
    elif current_role == "department_admin":
        dept_ids = await _get_admin_department_ids(session, current_user)
        if not dept_ids:
            return []
        depts = (
            await session.exec(
                select(Department)
                .where(
                    Department.id.in_(list(dept_ids)),
                    Department.status == "active",
                )
                .order_by(Department.name.asc())
            )
        ).all()
    else:
        return []

    return [{"id": str(dept.id), "name": dept.name, "org_id": str(dept.org_id)} for dept in depts]


@router.get("/organizations")
async def list_visible_organizations(
    session: DbSession,
    current_user: User = Depends(PermissionChecker(["view_admin_page"])),
) -> list[dict]:
    current_role = normalize_role(current_user.role)
    if current_role == "root":
        orgs = (await session.exec(select(Organization).order_by(Organization.name.asc()))).all()
    else:
        org_ids = await _get_admin_org_ids(session, current_user)
        if not org_ids:
            return []
        orgs = (
            await session.exec(
                select(Organization)
                .where(
                    Organization.id.in_(list(org_ids)),
                    Organization.status == "active",
                )
                .order_by(Organization.name.asc())
            )
        ).all()

    return [{"id": str(org.id), "name": org.name, "status": org.status} for org in orgs]


@router.get("/whoami", response_model=UserReadWithPermissions)
async def read_current_user(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """Retrieve the current user's data."""
    settings_service = get_settings_service()
    user_cache = UserCacheService(settings_service)

    try:
        cached_user = await user_cache.get_user(str(current_user.id))
        if not cached_user:
            user = await get_user_by_id(db, current_user.id)
            cached_user = user.model_dump()
            await user_cache.set_user(cached_user)
    except Exception:
        cached_user = current_user.model_dump()

    # DECO-03. The `if permission_cache:` branch called the cache method
    # directly, bypassing the shadow comparison in the module-level resolver --
    # and this is /whoami, the endpoint the UI uses to decide what to render.
    # The resolver already consults the cache, so this branch bought nothing
    # except a hole in the shadow.
    # No try/except: the previous one retried the SAME call it had just made,
    # so a real failure raised twice and the fallback caught nothing. The
    # resolver already degrades internally -- a control-plane outage falls back
    # to AgentCore's answer inside authz_source.resolve.
    user_permissions = await get_permissions_for_role(current_user.role)

    if not user_permissions:
        user_permissions = await get_permissions_for_role(current_user.role)

    organization_name = (
        await db.exec(
            select(Organization.name)
            .join(
                UserOrganizationMembership,
                UserOrganizationMembership.org_id == Organization.id,
            )
            .where(
                UserOrganizationMembership.user_id == current_user.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
            .order_by(Organization.created_at.asc())
        )
    ).first()
    organization_id = (
        await db.exec(
            select(Organization.id)
            .join(
                UserOrganizationMembership,
                UserOrganizationMembership.org_id == Organization.id,
            )
            .where(
                UserOrganizationMembership.user_id == current_user.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
            .order_by(Organization.created_at.asc())
        )
    ).first()

    department_id = (
        await db.exec(
            select(UserDepartmentMembership.department_id)
            .where(
                UserDepartmentMembership.user_id == current_user.id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
            .order_by(UserDepartmentMembership.assigned_at.asc())
        )
    ).first()

    # THE DEPARTMENT'S NAME, not just its id.
    #
    # `**cached_user` carries `agentcore_user.department_name`, a column that is
    # only written when somebody is created through AgentCore's own flow. A
    # person appointed from the platform side -- or from Helix's admin page,
    # which creates the binding and the membership together -- has an active
    # membership, a real department, and NULL in that column. The account menu
    # printed "N/A" for them while the admin table two clicks away printed the
    # right name, because `platform/backend/app/api/users.py` already resolves
    # it: `COALESCE(u.department_name, bind.unit_name)`.
    #
    # Reported as: added a Creator from the Workspace Admin for both products;
    # Helix showed the workspace and Agent Fabric's menu showed nothing.
    #
    # No new lookup path: `department_id` is resolved directly above from the
    # active membership, and `Department` is this codebase's model for
    # `platform_org_units` -- the very row that id points at. The column still
    # wins when it holds a value, so an AgentCore-native user is unaffected.
    department_name = cached_user.get("department_name")
    if not department_name and department_id:
        department_name = (
            await db.exec(select(Department.name).where(Department.id == department_id))
        ).first()

    return {
        **cached_user,
        "permissions": user_permissions,
        "organization_name": organization_name,
        "organization_id": organization_id,
        "department_id": department_id,
        "department_name": department_name,
    }


@router.get("/export-csv")
async def export_users_csv(
    *,
    q: str | None = None,
    role: str | None = None,
    organization_id: UUID | None = None,
    department_id: UUID | None = None,
    sort_by: str | None = None,
    sort_order: str | None = None,
    session: DbSession,
    current_admin: User = Depends(PermissionChecker(["view_admin_page"])),
):
    """Export visible users as a CSV file (respects role-based visibility)."""
    visible_user_ids = await _visible_user_ids_for_admin(session, current_admin)
    if not visible_user_ids:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Username", "Email", "Organization", "Department", "Role", "Active", "Created By", "Created At", "Updated At", "Expires At"])
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=users_export.csv"},
        )

    query: SelectOfScalar = select(User).where(
        User.id.in_(list(visible_user_ids)),
        User.deleted_at.is_(None),
    )
    if normalize_role(current_admin.role) != "root":
        query = query.where(User.role != "root")
    else:
        duplicate = aliased(User)
        current_identity = func.lower(func.coalesce(User.email, User.username))
        duplicate_identity = func.lower(func.coalesce(duplicate.email, duplicate.username))
        has_non_consumer_duplicate = exists(
            select(1).where(
                duplicate.id != User.id,
                duplicate_identity == current_identity,
                func.lower(duplicate.role) != "consumer",
            )
        )
        query = query.where(
            ~and_(func.lower(User.role) == "consumer", has_non_consumer_duplicate)
        )
    if role:
        query = query.where(User.role == normalize_role(role))
    if q:
        query = query.where(User.username.ilike(f"%{q}%"))
    if organization_id:
        org_exists = exists(
            select(1).where(
                UserOrganizationMembership.user_id == User.id,
                UserOrganizationMembership.org_id == organization_id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )
        query = query.where(org_exists)
    if department_id:
        dept_exists = exists(
            select(1).where(
                UserDepartmentMembership.user_id == User.id,
                UserDepartmentMembership.department_id == department_id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
        )
        query = query.where(dept_exists)

    sort_key = (sort_by or "").strip().lower()
    sort_dir = (sort_order or "asc").strip().lower()
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "asc"
    order_func = asc if sort_dir == "asc" else desc

    if sort_key == "username":
        query = query.order_by(order_func(User.username))
    elif sort_key == "role":
        query = query.order_by(order_func(User.role))
    elif sort_key == "created_at":
        query = query.order_by(order_func(User.create_at))
    elif sort_key == "updated_at":
        query = query.order_by(order_func(User.updated_at))
    else:
        query = query.order_by(User.username.asc())

    users = (await session.exec(query)).fetchall()

    user_ids = [user.id for user in users]
    creator_ids = [user.created_by for user in users if user.created_by]

    org_map: dict[UUID, str] = {}
    if user_ids:
        org_rows = (
            await session.exec(
                select(UserOrganizationMembership.user_id, Organization.name)
                .join(Organization, Organization.id == UserOrganizationMembership.org_id)
                .where(
                    UserOrganizationMembership.user_id.in_(user_ids),
                    UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                )
            )
        ).all()
        for uid, org_name in org_rows:
            if uid not in org_map:
                org_map[uid] = org_name

    dept_name_map: dict[UUID, str] = {}
    if user_ids:
        dept_rows = (
            await session.exec(
                select(UserDepartmentMembership.user_id, Department.name)
                .join(Department, Department.id == UserDepartmentMembership.department_id)
                .where(
                    UserDepartmentMembership.user_id.in_(user_ids),
                    UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                )
            )
        ).all()
        for uid, dept_name in dept_rows:
            if uid not in dept_name_map:
                dept_name_map[uid] = dept_name

    creator_map: dict[UUID, str] = {}
    if creator_ids:
        creator_rows = (
            await session.exec(select(User.id, User.username).where(User.id.in_(list(set(creator_ids)))))
        ).all()
        creator_map = {cid: cname for cid, cname in creator_rows}

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Username", "Email", "Organization", "Department", "Role", "Active", "Created By", "Created At", "Updated At", "Expires At"])

    for user in users:
        org_name = org_map.get(user.id, "")
        dept_name = dept_name_map.get(user.id) or user.department_name or ""
        created_by = creator_map.get(user.created_by) if user.created_by else (user.creator_email or "")
        created_at = user.create_at.strftime("%Y-%m-%d") if user.create_at else ""
        updated_at = user.updated_at.strftime("%Y-%m-%d") if user.updated_at else ""
        expires_at = ""
        if user.expires_at:
            if isinstance(user.expires_at, str):
                expires_at = user.expires_at[:10]
            else:
                expires_at = user.expires_at.strftime("%Y-%m-%d")

        role_display = (user.role or "").replace("_", " ").title()
        active_status = "Yes" if user.is_active else "No"
        if user.expires_at:
            exp_dt = user.expires_at if not isinstance(user.expires_at, str) else datetime.fromisoformat(user.expires_at.replace("Z", "+00:00"))
            if exp_dt <= datetime.now(timezone.utc):
                active_status = "Expired"

        writer.writerow([
            user.username or "",
            user.email or "",
            org_name,
            dept_name,
            role_display,
            active_status,
            created_by,
            created_at,
            updated_at,
            expires_at,
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=users_export.csv"},
    )


async def _reconcile_platform_bindings(session, current_admin) -> None:
    """Make the admin page truthful about people appointed from the platform.

    A person given an `agentcore` role from the platform side — the Helix
    admin's "also create in Agent Fabric" tick, or the control-plane console —
    exists here only as a role binding until they first sign in. Their user
    row is missing (or is signup's `consumer` floor), so the person the
    platform says administers a department was invisible on the one page an
    administrator checks.

    This provisions or upgrades those rows from the bindings, exactly as
    first-sign-in adoption would — same floor-only rule: an operator-edited
    role (anything not `consumer`) is never overwritten. Idempotent, scoped
    to the acting admin's organisations, and BEST-EFFORT: the list must
    render even when the reconcile cannot.
    """
    role_norm = normalize_role(getattr(current_admin, "role", ""))
    if role_norm not in {"root", "super_admin"}:
        return

    org_ids = [
        m.org_id
        for m in (await session.exec(
            select(UserOrganizationMembership).where(
                UserOrganizationMembership.user_id == current_admin.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )).all()
    ]
    if not org_ids:
        return

    try:
        nested = await session.begin_nested()
        for org_id in org_ids:
            # RLS on the platform tables reads app.org_id; set it the same way
            # grant_role_binding does, so this works from any session.
            await session.execute(
                text("SELECT set_config('app.org_id', :o, true)"),
                {"o": str(org_id)})
            rows = (await session.execute(text("""
                SELECT pr.person_id, pr.email, pr.display_name,
                       r.key AS role, b.scope_id,
                       (SELECT ou.name FROM platform_org_units ou
                         WHERE ou.id = b.scope_id) AS unit_name,
                       -- WHO APPOINTED THEM. The binding's grantor is the
                       -- provenance the Created By column exists to show; a
                       -- provisioned row without it reads as if nobody made
                       -- this person an admin.
                       gp.email     AS grantor_email,
                       gp.person_id AS grantor_person_id
                  FROM platform_role_bindings b
                  JOIN platform_roles r ON r.id = b.role_id AND r.app = 'agentcore'
                  JOIN platform_principals pr ON pr.id = b.subject_id
                  LEFT JOIN platform_principals gp ON gp.id = b.granted_by
                 WHERE b.org_id = :o AND b.revoked_at IS NULL
                   AND (b.valid_to IS NULL OR b.valid_to > now())
                   AND r.key NOT IN ('consumer', 'root')
                   -- A deactivated or removed person gets no row from here: that is how a removed department
                   -- admin came back as a live account nobody created (2026-10-29). Activate brings them back.
                   AND pr.deprovisioned_at IS NULL
            """), {"o": str(org_id)})).mappings().all()

            for row in rows:
                email = (row["email"] or "").strip().lower()
                if not email:
                    continue
                user = (await session.exec(
                    select(User).where(
                        User.deleted_at.is_(None),
                        or_(func.lower(User.email) == email,
                            func.lower(User.username) == email),
                    ))).first()
                role_key = normalize_role(row["role"])

                # The grantor's local account, when they have one, so the
                # Created By column carries a name a person can be asked
                # about. `creator_email` carries the fact even when the
                # grantor has never opened Agent Fabric themselves.
                # A self-granted binding (a seeded super admin) names no
                # creator — "created by themselves" is noise, not provenance.
                self_granted = (
                    row["grantor_person_id"] is not None
                    and str(row["grantor_person_id"]) == str(row["person_id"])
                )
                grantor = None
                if row["grantor_person_id"] and not self_granted:
                    grantor = (await session.exec(
                        select(User).where(
                            User.deleted_at.is_(None),
                            User.platform_person_id == row["grantor_person_id"],
                        ))).first()
                grantor_email = (
                    None if self_granted
                    else (row["grantor_email"] or "").strip().lower() or None
                )

                if user is None:
                    user = User(
                        username=email,
                        email=email,
                        display_name=row["display_name"],
                        # Never used — they authenticate at the control plane.
                        password=secrets.token_urlsafe(32),
                        role=role_key,
                        is_active=True,
                        platform_person_id=row["person_id"],
                        department_name=row["unit_name"],
                        created_by=grantor.id if grantor else None,
                        creator_email=grantor_email,
                    )
                    session.add(user)
                    await session.flush()
                elif normalize_role(user.role) == "consumer" or (
                    # A reconcile-managed row that predates provenance being
                    # carried: no creator recorded anywhere. Only NULLs are
                    # filled — a row an operator created through add_user
                    # always carries created_by and is never touched here.
                    user.created_by is None and not user.creator_email
                ):
                    if normalize_role(user.role) == "consumer":
                        # The floor row only. A role an operator set by hand
                        # is authoritative and never overwritten from here.
                        user.role = role_key
                    if not user.department_name:
                        user.department_name = row["unit_name"]
                    if not user.platform_person_id:
                        user.platform_person_id = row["person_id"]
                    if user.created_by is None and grantor is not None:
                        user.created_by = grantor.id
                    if not user.creator_email and grantor_email:
                        user.creator_email = grantor_email
                    session.add(user)
                else:
                    continue

                role_entity = (await session.exec(
                    select(Role).where(Role.app == "agentcore",
                                       func.lower(Role.name) == role_key))).first()
                if role_entity is None:
                    continue
                await _ensure_org_membership(
                    session, user_id=user.id, org_id=org_id,
                    role_id=role_entity.id, actor_user_id=current_admin.id)
                if row["scope_id"] and role_key in {"department_admin", "developer",
                                                    "business_user"}:
                    dept = await session.get(Department, row["scope_id"])
                    if dept is not None:
                        await _ensure_department_membership(
                            session, user_id=user.id, org_id=org_id,
                            department_id=dept.id, role_id=role_entity.id,
                            actor_user_id=current_admin.id)
        await nested.commit()
        await session.commit()
    except Exception as exc:  # noqa: BLE001 — the list must render regardless
        try:
            if nested.is_active:
                await nested.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning(f"Platform-binding reconcile skipped: {type(exc).__name__}: {exc}")


@router.get("/", response_model=UsersResponse)
async def read_all_users(
    *,
    skip: int = Query(0, ge=0, le=100_000),
    limit: int = Query(10, ge=1, le=100),
    role: str | None = None,
    q: str | None = None,
    organization_id: UUID | None = None,
    department_id: UUID | None = None,
    sort_by: str | None = None,
    sort_order: str | None = None,
    session: DbSession,
    current_admin: User = Depends(PermissionChecker(["view_admin_page"])),
) -> UsersResponse:
    """Retrieve a list of users from the database with hierarchy-aware visibility."""
    # People appointed from the platform side become rows here the moment an
    # admin looks, not the moment the person signs in. Best-effort; see the
    # function's docstring.
    await _reconcile_platform_bindings(session, current_admin)
    visible_user_ids = await _visible_user_ids_for_admin(session, current_admin)
    if not visible_user_ids:
        return UsersResponse(total_count=0, users=[])

    query: SelectOfScalar = select(User).where(
        User.id.in_(list(visible_user_ids)),
        User.deleted_at.is_(None),
    )
    if normalize_role(current_admin.role) != "root":
        query = query.where(User.role != "root")
    else:
        duplicate = aliased(User)
        current_identity = func.lower(func.coalesce(User.email, User.username))
        duplicate_identity = func.lower(func.coalesce(duplicate.email, duplicate.username))
        has_non_consumer_duplicate = exists(
            select(1).where(
                duplicate.id != User.id,
                duplicate_identity == current_identity,
                func.lower(duplicate.role) != "consumer",
            )
        )
        query = query.where(
            ~and_(func.lower(User.role) == "consumer", has_non_consumer_duplicate)
        )
    if role:
        query = query.where(User.role == normalize_role(role))
    if q:
        query = query.where(User.username.ilike(f"%{q}%"))

    if organization_id:
        org_exists = exists(
            select(1).where(
                UserOrganizationMembership.user_id == User.id,
                UserOrganizationMembership.org_id == organization_id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )
        query = query.where(org_exists)

    if department_id:
        dept_exists = exists(
            select(1).where(
                UserDepartmentMembership.user_id == User.id,
                UserDepartmentMembership.department_id == department_id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
        )
        query = query.where(dept_exists)

    sort_key = (sort_by or "").strip().lower()
    sort_dir = (sort_order or "asc").strip().lower()
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "asc"
    order_func = asc if sort_dir == "asc" else desc

    if sort_key:
        if sort_key == "organization":
            org_name_subq = (
                select(Organization.name)
                .join(
                    UserOrganizationMembership,
                    Organization.id == UserOrganizationMembership.org_id,
                )
                .where(
                    UserOrganizationMembership.user_id == User.id,
                    UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                )
                .order_by(Organization.name.asc())
                .limit(1)
                .scalar_subquery()
            )
            query = query.order_by(order_func(org_name_subq), User.username.asc())
        elif sort_key == "department":
            dept_name_subq = (
                select(Department.name)
                .join(
                    UserDepartmentMembership,
                    Department.id == UserDepartmentMembership.department_id,
                )
                .where(
                    UserDepartmentMembership.user_id == User.id,
                    UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                )
                .order_by(Department.name.asc())
                .limit(1)
                .scalar_subquery()
            )
            query = query.order_by(order_func(dept_name_subq), User.username.asc())
        elif sort_key == "username":
            query = query.order_by(order_func(User.username))
        elif sort_key == "role":
            query = query.order_by(order_func(User.role))
        elif sort_key == "created_at":
            query = query.order_by(order_func(User.create_at))
        elif sort_key == "updated_at":
            query = query.order_by(order_func(User.updated_at))

    query = query.offset(skip).limit(limit)
    users = (await session.exec(query)).fetchall()

    count_query = select(func.count(distinct(User.id))).select_from(User).where(
        User.id.in_(list(visible_user_ids)),
        User.deleted_at.is_(None),
    )
    if normalize_role(current_admin.role) != "root":
        count_query = count_query.where(User.role != "root")
    else:
        duplicate = aliased(User)
        current_identity = func.lower(func.coalesce(User.email, User.username))
        duplicate_identity = func.lower(func.coalesce(duplicate.email, duplicate.username))
        has_non_consumer_duplicate = exists(
            select(1).where(
                duplicate.id != User.id,
                duplicate_identity == current_identity,
                func.lower(duplicate.role) != "consumer",
            )
        )
        count_query = count_query.where(
            ~and_(func.lower(User.role) == "consumer", has_non_consumer_duplicate)
        )
    if role:
        count_query = count_query.where(User.role == normalize_role(role))
    if q:
        count_query = count_query.where(User.username.ilike(f"%{q}%"))
    if organization_id:
        org_exists = exists(
            select(1).where(
                UserOrganizationMembership.user_id == User.id,
                UserOrganizationMembership.org_id == organization_id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
            )
        )
        count_query = count_query.where(org_exists)
    if department_id:
        dept_exists = exists(
            select(1).where(
                UserDepartmentMembership.user_id == User.id,
                UserDepartmentMembership.department_id == department_id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
        )
        count_query = count_query.where(dept_exists)
    total_count = (await session.exec(count_query)).first()

    user_ids = [user.id for user in users]
    creator_ids = [user.created_by for user in users if user.created_by]

    org_rows = []
    if user_ids:
        org_rows = (
            await session.exec(
                select(UserOrganizationMembership.user_id, Organization.name)
                .join(Organization, Organization.id == UserOrganizationMembership.org_id)
                .where(
                    UserOrganizationMembership.user_id.in_(user_ids),
                    UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                )
            )
        ).all()

    org_map: dict[UUID, str] = {}
    for uid, org_name in org_rows:
        if uid not in org_map:
            org_map[uid] = org_name

    dept_rows = []
    if user_ids:
        dept_rows = (
            await session.exec(
                select(
                    UserDepartmentMembership.user_id,
                    UserDepartmentMembership.department_id,
                    Department.name,
                )
                .join(Department, Department.id == UserDepartmentMembership.department_id)
                .where(
                    UserDepartmentMembership.user_id.in_(user_ids),
                    UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                )
            )
        ).all()
    dept_map: dict[UUID, UUID] = {}
    dept_name_map: dict[UUID, str] = {}
    for uid, dept_id_value, dept_name in dept_rows:
        if uid not in dept_map:
            dept_map[uid] = dept_id_value
        if uid not in dept_name_map:
            dept_name_map[uid] = dept_name

    creator_map: dict[UUID, str] = {}
    if creator_ids:
        creator_rows = (
            await session.exec(select(User.id, User.username).where(User.id.in_(list(set(creator_ids)))))
        ).all()
        creator_map = {creator_id: creator_username for creator_id, creator_username in creator_rows}

    # THE PLATFORM DECIDES WHO IS ACTIVE. A row here can say active while its person is deactivated or removed in
    # the platform -- a removed admin came back as one (2026-10-29) -- and they cannot sign in, so the list says
    # so, and the Active box offers Activate. Read-only: the row itself changes only when someone activates them.
    switched_off: set = set()
    persons = [u.platform_person_id for u in users if u.platform_person_id]
    if persons:
        admin_orgs = None if normalize_role(current_admin.role) == "root" else [
            m.org_id for m in (await session.exec(select(UserOrganizationMembership).where(
                UserOrganizationMembership.user_id == current_admin.id,
                UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES))))).all()]
        switched_off = set((await session.execute(text("""
            SELECT DISTINCT person_id FROM platform_principals
             WHERE person_id = ANY(:p) AND type = 'human' AND deprovisioned_at IS NOT NULL
               AND (CAST(:orgs AS uuid[]) IS NULL OR org_id = ANY(CAST(:orgs AS uuid[])))"""),
            {"p": persons, "orgs": admin_orgs})).scalars().all())

    return UsersResponse(
        total_count=total_count,
        users=[
            UserRead(
                **(user.model_dump(exclude={"department_name", "department_id"})
                   | ({"is_active": False} if user.platform_person_id in switched_off else {})),
                organization_name=org_map.get(user.id),
                department_name=dept_name_map.get(user.id) or user.department_name,
                department_id=dept_map.get(user.id),
                created_by_username=creator_map.get(user.created_by) if user.created_by else None,
            )
            for user in users
        ],
    )


@router.get("/{user_id}/department-change-check")
async def get_department_change_check(
    user_id: UUID,
    target_department_id: UUID,
    session: DbSession,
    current_user: User = Depends(PermissionChecker(["view_admin_page"])),
) -> dict:
    target_user = await get_user_by_id(session, user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    visible_user_ids = await _visible_user_ids_for_admin(session, current_user)
    if user_id not in visible_user_ids:
        raise HTTPException(status_code=403, detail="Permission denied")

    current_role = normalize_role(current_user.role)
    if current_role not in {"root", "super_admin"}:
        raise HTTPException(status_code=403, detail="Only root or super admin can change departments.")

    current_department_id = (
        await session.exec(
            select(UserDepartmentMembership.department_id).where(
                UserDepartmentMembership.user_id == user_id,
                UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
            )
        )
    ).first()

    if not current_department_id or current_department_id == target_department_id:
        return {"can_change": True, "detail": None}

    # Their work stays behind with the department's admin (user_removal.hand_over_on_move), so nothing published
    # stops a move any more.
    return {"can_change": True, "detail": None}


async def _move_user_to_department(
    session: DbSession,
    *,
    actor: User,
    target_user: User,
    target_department_id: UUID,
) -> None:
    actor_role = normalize_role(actor.role)
    if actor_role not in {"root", "super_admin"}:
        raise HTTPException(status_code=403, detail="Only root or super admin can change departments.")

    department_query = select(Department).where(
        Department.id == target_department_id,
        Department.status == "active",
    )
    if actor_role == "super_admin":
        org_ids = await _get_admin_org_ids(session, actor)
        if not org_ids:
            raise HTTPException(status_code=403, detail="Permission denied")
        department_query = department_query.where(Department.org_id.in_(list(org_ids)))

    target_department = (await session.exec(department_query)).first()
    if not target_department:
        raise HTTPException(status_code=400, detail="Invalid target department.")

    target_role = normalize_role(target_user.role)
    # Root and super-admin are org-/system-scoped, not department-scoped, so a
    # plain department-change makes no sense for them. department_admin can
    # move — but only when they have no users under them and no published
    # agents (the caller in patch_user enforces those preconditions).
    if target_role in {"root", "super_admin"}:
        raise HTTPException(status_code=400, detail="Department change is not supported for root or super admin users.")

    target_role_entity = await _get_role_entity(session, target_role)

    # THEIR WORK STAYS IN THE OLD DEPARTMENT, with its admin (deletion plan U1). This used to delete every agent,
    # project, knowledge base and MCP server the person had ever made.
    from agentcore.api.user_removal import _departments_of, hand_over_on_move

    await hand_over_on_move(session, actor, target_user, await _departments_of(session, target_user) - {target_department_id})

    await session.exec(
        update(UserDepartmentMembership)
        .where(
            UserDepartmentMembership.user_id == target_user.id,
            UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
        )
        .values(
            status="inactive",
            updated_at=datetime.now(timezone.utc),
        )
    )

    await session.exec(
        update(UserOrganizationMembership)
        .where(
            UserOrganizationMembership.user_id == target_user.id,
            UserOrganizationMembership.org_id != target_department.org_id,
            UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
        )
        .values(
            status="inactive",
            updated_at=datetime.now(timezone.utc),
        )
    )

    await _ensure_org_membership(
        session,
        user_id=target_user.id,
        org_id=target_department.org_id,
        role_id=target_role_entity.id,
        actor_user_id=actor.id,
    )
    await _ensure_department_membership(
        session,
        user_id=target_user.id,
        org_id=target_department.org_id,
        department_id=target_department.id,
        role_id=target_role_entity.id,
        actor_user_id=actor.id,
    )

    # `department.admin_user_id` was dropped; the admin is a binding now.
    from agentcore.services.auth.dept_admin import resolve as _resolve_dept_admin

    _target_admin_id = await _resolve_dept_admin(target_department)
    target_department_admin = (await session.get(User, _target_admin_id)
                               if _target_admin_id else None)
    target_user.department_name = target_department.name
    target_user.department_admin = _target_admin_id
    target_user.department_admin_email = (
        target_department_admin.username if target_department_admin else None
    )
    target_user.updated_at = datetime.now(timezone.utc)
    session.add(target_user)


@router.patch("/{user_id}", response_model=UserRead)
async def patch_user(
    user_id: UUID,
    user_update: UserUpdate,
    user: CurrentActiveUser,
    response: Response,
    session: DbSession,
) -> User:
    """Update an existing user's data."""
    update_password = bool(user_update.password)
    non_password_updates = {
        key: value
        for key, value in user_update.model_dump(exclude_unset=True).items()
        if key != "password"
    }

    if user.id != user_id:
        visible_user_ids = await _visible_user_ids_for_admin(session, user)
        if user_id not in visible_user_ids:
            raise HTTPException(status_code=403, detail="Permission denied")
        user_permissions = await get_permissions_for_role(user.role)
        if "view_admin_page" not in user_permissions:
            raise HTTPException(status_code=403, detail="Permission denied")
    if update_password:
        if not user.is_superuser:
            raise HTTPException(status_code=400, detail="You can't change your password here")
        user_update.password = get_password_hash(user_update.password)

    # DECO-01.5.c · A ROLE CHANGE IS GATED WHETHER OR NOT A PASSWORD CAME WITH IT.
    #
    # These four statements used to live inside `if update_password:` above, so
    # a PATCH carrying {"role": "root"} and no password took neither branch:
    # the assignability check never ran, and is_superuser was never recomputed.
    # Any role -- including root -- could be assigned by anyone able to reach
    # this route, bypassing the rule that a department_admin may not create a
    # super_admin.
    #
    # It is also the mechanical source of the role <-> is_superuser divergence
    # in the data: one path recomputes the flag and the other does not.
    #
    # Fixing it BEFORE Gate G2 matters. That gate backfills AgentCore's roles
    # into control-plane bindings, and a backfill run against escalated roles
    # would replicate every one of them faithfully and call it the baseline.
    if user_update.role:
        user_update.role = normalize_role(user_update.role)
        assignable_roles = await _assignable_roles_for_creator(session, normalize_role(user.role))
        if user_update.role not in assignable_roles:
            raise HTTPException(status_code=403, detail="Selected role is not assignable by current user.")
        user_update.is_superuser = user_update.role in {"super_admin", "department_admin", "root"}

    if user_db := await get_user_by_id(session, user_id):
        previous_values = {
            "username": user_db.username,
            "email": user_db.email,
            "display_name": user_db.display_name,
            "role": user_db.role,
            "is_active": user_db.is_active,
            "department_name": user_db.department_name,
            "department_admin_email": user_db.department_admin_email,
            "country": user_db.country,
            "organization_name": _strip_or_none(user_update.organization_name),
        }

        # Lazily populated once — reused for both role-change and dept-move checks.
        has_managed_users: bool | None = None

        # Don't allow demoting a department admin while their department still
        # has active users under them — otherwise the department is left with
        # no admin. Reassign / remove the users first, or promote a new admin.
        if user_update.role is not None:
            requested_role = normalize_role(user_update.role)
            current_role = normalize_role(user_db.role)
            if current_role == "department_admin" and requested_role != "department_admin":
                has_managed_users = await _target_has_managed_users(session, user_db)
                if has_managed_users:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "This department admin still has users under them. "
                            "Reassign or remove those users (or assign a new "
                            "department admin) before changing this user's role."
                        ),
                    )

            # Don't allow promoting a user who's already a member of someone
            # else's department to department_admin. They were created under
            # another admin, and promotion leaves them with the role but no
            # department to admin (control panel and dept-scoped views show
            # nothing). Create a fresh dept admin user instead.
            if (
                requested_role == "department_admin"
                and current_role != "department_admin"
                and await _target_belongs_to_department(session, user_db)
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This user already belongs to a department under another "
                        "department admin and cannot be promoted to department "
                        "admin. Create a new user for this role instead."
                    ),
                )

        requested_department_id = user_update.department_id
        # Only look up the user's current department if a target dept was
        # requested — otherwise the lookup is unused and just adds a DB
        # roundtrip to every non-department edit.
        if requested_department_id:
            current_department_id = (
                await session.exec(
                    select(UserDepartmentMembership.department_id).where(
                        UserDepartmentMembership.user_id == user_db.id,
                        UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
                    )
                )
            ).first()
            department_change_requested = (
                requested_department_id != current_department_id
            )
        else:
            department_change_requested = False
        if department_change_requested and normalize_role(user.role) in {"root", "super_admin"}:
            # Block the move if the user being moved is a dept admin who
            # still has subordinates — otherwise the old department is left
            # without an admin and the moved admin becomes "rootless" in the
            # new dept while still owning users in the old one.
            if has_managed_users is None:
                has_managed_users = await _target_has_managed_users(session, user_db)
            if has_managed_users:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This user still has users under them and cannot be "
                        "moved to a different department. Reassign or remove "
                        "those users first."
                    ),
                )
            await _move_user_to_department(
                session,
                actor=user,
                target_user=user_db,
                target_department_id=requested_department_id,
            )
            user_update.department_id = None

        # Root promoting/editing a super admin must also ensure org membership mapping.
        if normalize_role(user.role) == "root" and user_update.role == "super_admin":
            organization_name = _strip_or_none(user_update.organization_name)
            organization_description = _strip_or_none(user_update.organization_description)

            if not organization_name:
                existing_super_admin_org = (
                    await session.exec(
                        select(UserOrganizationMembership).where(
                            UserOrganizationMembership.user_id == user_db.id,
                            UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
                        )
                    )
                ).first()
                if not existing_super_admin_org:
                    raise HTTPException(
                        status_code=400,
                        detail="Organization name is required for super admin.",
                    )
                # Back-fill any missing Langfuse binding for the existing org.
                existing_org = await session.get(
                    Organization, existing_super_admin_org.org_id
                )
                if existing_org:
                    await _ensure_langfuse_org_admin_binding(
                        session,
                        org=existing_org,
                        actor=user,
                    )
            else:
                organization = await _find_organization_by_normalized_name(
                    session,
                    organization_name,
                )
                if not organization:
                    organization = Organization(
                        name=organization_name,
                        description=organization_description,
                        status="active",
                        owner_user_id=user_db.id,
                        created_by=user.id,
                        updated_by=user.id,
                    )
                    session.add(organization)
                    await session.flush()

                _role_map = {
                    r.name: r
                    for r in (
                        await session.exec(select(Role).where(
                            Role.name.in_(["super_admin", "root"]),
                            Role.app == "agentcore"))
                    ).all()
                }
                super_admin_role = _role_map.get("super_admin")
                root_role = _role_map.get("root")
                if not super_admin_role or not root_role:
                    raise HTTPException(status_code=500, detail="Required roles are not configured.")

                await _ensure_org_membership(
                    session,
                    user_id=user_db.id,
                    org_id=organization.id,
                    role_id=super_admin_role.id,
                    actor_user_id=user.id,
                )

                await _ensure_org_membership(
                    session,
                    user_id=user.id,
                    org_id=organization.id,
                    role_id=root_role.id,
                    actor_user_id=user.id,
                )

                # Mirror the org/admin-project into Langfuse. Idempotent — if the
                # org already has an active binding, the service short-circuits.
                # Without this call, promoting a previously-registered user to
                # super_admin via PATCH leaves Langfuse out of sync with the
                # MiCore org.
                await _ensure_langfuse_org_admin_binding(
                    session,
                    org=organization,
                    actor=user,
                )

        if not update_password:
            user_update.password = user_db.password
        user_data = user_update.model_dump(exclude_unset=True)
        user_field_changes = any(
            hasattr(user_db, attr) and value is not None
            for attr, value in user_data.items()
        )
        if not user_field_changes:
            await session.commit()
            await session.refresh(user_db)
            if non_password_updates:
                resolved_org_name = await _resolve_user_organization_name(session, user_db.id)
                email_sent, email_detail = await send_user_notification_email(
                    settings=get_settings_service().settings,
                    recipient_email=_notification_recipient_for_user(user_db),
                    recipient_name=_display_name_for_user(user_db),
                    subject="Your MiCore profile was updated",
                    headline="Your MiCore profile was updated",
                    intro_text="Your account details were updated in MiCore.",
                    summary_text="No additional field changes were detected, but this action was recorded.",
                    actor_name=_display_name_for_user(user),
                    changed_fields=["Profile information reviewed."],
                    organization_name=resolved_org_name or _strip_or_none(user_update.organization_name),
                    department_name=user_db.department_name,
                )
                _format_notification_email_status(
                    response,
                    sent=email_sent,
                    detail=email_detail,
                )
            return user_db
        updated_user = await update_user(user_db, user_update, session)
        if non_password_updates:
            resolved_org_name = await _resolve_user_organization_name(session, updated_user.id)
            email_sent, email_detail = await send_user_notification_email(
                settings=get_settings_service().settings,
                recipient_email=_notification_recipient_for_user(updated_user),
                recipient_name=_display_name_for_user(updated_user),
                subject="Your MiCore profile was updated",
                headline="Your MiCore profile was updated",
                intro_text="Your account details were updated in MiCore.",
                summary_text="Please review the changed fields below.",
                actor_name=_display_name_for_user(user),
                changed_fields=_build_update_user_email_details(
                    previous_values=previous_values,
                    current_user=updated_user,
                    requested_updates=non_password_updates,
                ),
                organization_name=resolved_org_name or _strip_or_none(user_update.organization_name),
                department_name=updated_user.department_name,
            )
            _format_notification_email_status(
                response,
                sent=email_sent,
                detail=email_detail,
            )
        return updated_user
    raise HTTPException(status_code=404, detail="User not found")


@router.patch("/{user_id}/reset-password", response_model=UserRead)
async def reset_password(
    user_id: UUID,
    user_update: UserUpdate,
    user: CurrentActiveUser,
    session: DbSession,
) -> User:
    """Reset a user's password."""
    if user_id != user.id:
        raise HTTPException(status_code=400, detail="You can't change another user's password")

    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if verify_password(user_update.password, user.password):
        raise HTTPException(status_code=400, detail="You can't use your current password")
    user.password = get_password_hash(user_update.password)
    await session.commit()
    await session.refresh(user)
    return user


