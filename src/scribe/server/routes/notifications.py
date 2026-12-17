"""Which notifications are on, and the in-app notices shown when the OS cannot show them."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StrictBool

from scribe.events.models import NoticesChanged, SettingsChanged
from scribe.notifications.service import Notice
from scribe.server.errors import ERROR_RESPONSES, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]


class CategoryInfo(BaseModel):
    id: str
    label: str
    enabled: bool


class NotificationSettings(BaseModel):
    categories: list[CategoryInfo]


class CategoryChange(BaseModel):
    enabled: StrictBool


class NoticeActionInfo(BaseModel):
    id: str
    label: str


class NoticeInfo(BaseModel):
    id: str
    category: str
    title: str
    body: str
    actions: list[NoticeActionInfo]
    page: str | None


def _info(notice: Notice) -> NoticeInfo:
    return NoticeInfo(
        id=notice.id,
        category=notice.category,
        title=notice.title,
        body=notice.body,
        actions=[NoticeActionInfo(id=a.id, label=a.label) for a in notice.actions],
        page=notice.page,
    )


@router.get("/notifications/settings", operation_id="notificationSettings")
def notification_settings(services: Running) -> NotificationSettings:
    return NotificationSettings(
        categories=[
            CategoryInfo(id=c.id, label=c.label, enabled=enabled)
            for c, enabled in services.notifications.categories_view()
        ]
    )


@router.put(
    "/notifications/settings/{category}", operation_id="saveNotificationSetting", status_code=204
)
def save_notification_setting(category: str, change: CategoryChange, services: Running) -> None:
    # Held apart from delete all and restore, or the choice could land in the new data.
    with services.onboarding.changing():
        removed = services.notifications.set_enabled(category, change.enabled, announce=False)
    services.events.publish(SettingsChanged(area="notifications"))
    if removed:
        services.events.publish(NoticesChanged())


@router.get("/notices", operation_id="notices")
def notices(services: Running) -> list[NoticeInfo]:
    return [_info(n) for n in services.notifications.notices()]


@router.delete("/notices/{notice_id}", operation_id="dismissNotice", status_code=204)
def dismiss_notice(notice_id: str, services: Running) -> None:
    services.notifications.dismiss(notice_id)


@router.post(
    "/notices/{notice_id}/actions/{action_id}", operation_id="runNoticeAction", status_code=204
)
def run_notice_action(notice_id: str, action_id: str, services: Running) -> None:
    services.notifications.run_action(notice_id, action_id)
