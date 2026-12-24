"""Publishing adapters: local bundle copy and Posit Connect visitor-scoped publish."""
from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .config import Config
from .auth import ConnectClientProvider
from .identity import AuthError
from .models import Dashboard


class PublisherError(RuntimeError):
    pass


@dataclass
class PublishedContent:
    guid: str
    url: str


class Publisher(Protocol):
    def publish(
        self,
        dashboard: Dashboard,
        bundle_dir: str,
        *,
        headers: dict[str, str] | None,
        session_token: str | None = None,
    ) -> PublishedContent: ...


class NoPublisher:
    """Publisher used when publication is handled outside the app."""

    def publish(self, dashboard: Dashboard, bundle_dir: str, *, headers=None, session_token=None) -> PublishedContent:
        raise PublisherError(
            "publishing requires Q2DASH_PUBLISHER=connect; with Q2DASH_PUBLISHER=none use Export Shiny bundle instead"
        )


class LocalBundlePublisher:
    """Development publisher: copies the bundle to a local exports directory."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def publish(self, dashboard: Dashboard, bundle_dir: str, *, headers=None, session_token=None) -> PublishedContent:
        target = self.root / f"{dashboard.slug}-{uuid.uuid4().hex[:6]}"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(bundle_dir, target)
        return PublishedContent(guid=target.name, url=target.as_uri())


class ConnectPublisher:
    """Publishes a Shiny for Python bundle to Posit Connect as the viewer.

    The dashboard's app owner/editors are mirrored to Connect content roles
    ("owner"/"editor"). If role assignment fails, publishing fails rather than
    leaving incorrect permissions.
    """

    def __init__(
        self,
        config: Config,
        client_provider: ConnectClientProvider,
        deployer: Any = None,
    ) -> None:
        self.config = config
        self.client_provider = client_provider
        self.deployer = deployer or self._default_deployer

    def _default_deployer(self, client: Any, guid: str, bundle_dir: str, title: str) -> None:
        try:
            from rsconnect.actions import deploy_app  # type: ignore
            from rsconnect.models import AppModes  # type: ignore
        except ImportError as exc:
            raise PublisherError("the `rsconnect-python` package is required for Connect publishing") from exc
        deploy_app(
            server=client.cfg.url,
            api_key=client.cfg.api_key,
            app_id=guid,
            new=False,
            title=title,
            directory=bundle_dir,
            app_mode=AppModes.PYTHON_SHINY,
        )

    @staticmethod
    def _user_guid(client: Any, username: str) -> str:
        user = None
        try:
            user = client.users.find_one(username=username)
        except TypeError:
            pass
        except Exception:
            user = None
        if user is None:
            try:
                for candidate in client.users.find():
                    if candidate.get("username") == username or candidate.get("email") == username:
                        user = candidate
                        break
            except Exception as exc:
                raise PublisherError(f"could not resolve Connect user {username!r}: {exc}") from exc
        if user is None:
            raise PublisherError(f"Connect user {username!r} was not found")
        return str(user["guid"])

    def _set_roles(self, client: Any, item: Any, dashboard: Dashboard) -> None:
        try:
            existing = {p.get("principal_guid"): p for p in item.permissions.find()}
        except Exception:
            existing = {}
        desired: dict[str, str] = {}
        owner_guid = self._user_guid(client, dashboard.owner)
        desired[owner_guid] = "owner"
        for editor in dashboard.editors:
            editor_guid = self._user_guid(client, editor)
            if editor_guid != owner_guid:
                desired[editor_guid] = "editor"
        for principal_guid, role in desired.items():
            permission = existing.get(principal_guid)
            try:
                if permission is not None:
                    permission.update(role=role)
                else:
                    item.permissions.create(principal_guid=principal_guid, principal_type="user", role=role)
            except Exception as exc:
                raise PublisherError(
                    f"could not assign Connect role {role!r} to {principal_guid!r}: {exc}"
                ) from exc

    def publish(
        self,
        dashboard: Dashboard,
        bundle_dir: str,
        *,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
    ) -> PublishedContent:
        client = self.client_provider.client(headers, session_token)
        try:
            if dashboard.connect_content_guid:
                try:
                    item = client.content.get(dashboard.connect_content_guid)
                    item.update(title=dashboard.name, description=f"q2dash dashboard: {dashboard.name}")
                except Exception:
                    item = None
            else:
                item = None
            if item is None:
                item = client.content.create(
                    name=dashboard.slug,
                    title=dashboard.name,
                    description=f"q2dash dashboard: {dashboard.name}",
                    access_type="acl",
                )
            guid = str(item["guid"])
            self.deployer(client, guid, bundle_dir, dashboard.name)
            self._set_roles(client, item, dashboard)
            base = str(getattr(getattr(client, "cfg", None), "url", "") or self.config.connect_server or "").rstrip("/")
            url = f"{base}/content/{guid}/" if base else guid
            return PublishedContent(guid=guid, url=url)
        except (PublisherError, AuthError):
            raise
        except Exception as exc:
            raise PublisherError(f"Connect publish failed: {exc}") from exc
