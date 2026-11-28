import datetime
from typing import Optional

import humanize

from config.loader import connections_observer, wghub, xray_worker
from core.db.db_works import OrganizationRepository
from core.utils.date_utils import fmt_msk_date, utcnow
from core.utils.subscription_utils import renew_organization_subscription


def build_organization_info(org_repo: OrganizationRepository) -> str:
    """Returns human-readable data about an Organization. Recommended to use `parse_mode="HTML"`.

    Args:
        org_repo (OrganizationRepository): Organization repository object

    Returns:
        str: Human-readable data about Organization
    """
    members = org_repo.get_members()
    owners = org_repo.get_owners()

    if org_repo.orgdata.subscription_expiry:
        expire_time = f'Подписка истекает <b>{fmt_msk_date(org_repo.orgdata.subscription_expiry)}</b>\n'
        if org_repo.orgdata.subscription_expiry > utcnow():
            expire_time += f'Осталось времени: <b>{humanize.naturaldelta(org_repo.orgdata.subscription_expiry - utcnow(), months=False)}</b>'
        else:
            expire_time += "❌ Подписка истекла"
    else:
        expire_time = "❌ Не оплачено"

    return f"""🏢 <b>Организация:</b> <code>{org_repo.orgdata.name}</code> (ID: <code>{org_repo.orgdata.org_id}</code>)

🕓 <b>Информация о подписке</b>:
<blockquote>{expire_time}</blockquote>

👥 <b>Количество участников</b>: <b>{len(members)}</b>
👑 <b>Владельцы</b>: {', '.join([f'<code>{owner.name} ({owner.user_id})</code>' for owner in owners])}
"""


def extend_organization_subscription_time(org: OrganizationRepository, time_to_add: datetime.timedelta) -> bool:
    """Extends the organization subscription expiry and synchronizes it to all members.

    Args:
        org (OrganizationRepository): Organization repository object
        time_to_add (datetime.timedelta): Time to add to the current expiry

    Returns:
        bool: True if the operation was successful, False otherwise.
    """
    return renew_organization_subscription(
        org,
        time_to_add,
        wghub=wghub,
        xray_worker=xray_worker,
        connections_observer=connections_observer
    )
