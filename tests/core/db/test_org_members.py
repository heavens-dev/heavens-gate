from core.db.db_works import ClientFactory, OrganizationFactory
from core.db.enums import ClientStatusChoices


def create_member(user_id: int, org, status: ClientStatusChoices) -> None:
    ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
    org.add_member(user_id)
    ClientFactory(user_id=user_id).get_client().set_status(status)


def test_set_status_to_members_unlocks_time_locked_members(db):
    org = OrganizationFactory.create_organization("Org")
    create_member(1, org, ClientStatusChoices.STATUS_EXPIRED)
    create_member(2, org, ClientStatusChoices.STATUS_CREATED)

    assert org.set_status_to_members(ClientStatusChoices.STATUS_ACTIVE) is True

    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_ACTIVE
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_ACTIVE


def test_set_status_to_members_keeps_manual_bans(db):
    org = OrganizationFactory.create_organization("Org")
    create_member(1, org, ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    create_member(2, org, ClientStatusChoices.STATUS_EXPIRED)

    org.set_status_to_members(ClientStatusChoices.STATUS_ACTIVE)

    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_ACTIVE


def test_set_status_to_members_keeps_live_connection_state(db):
    org = OrganizationFactory.create_organization("Org")
    create_member(1, org, ClientStatusChoices.STATUS_CONNECTED)
    create_member(2, org, ClientStatusChoices.STATUS_DISCONNECTED)

    org.set_status_to_members(ClientStatusChoices.STATUS_ACTIVE)

    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_CONNECTED
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_DISCONNECTED


def test_set_status_to_members_does_not_touch_foreign_users(db):
    org = OrganizationFactory.create_organization("Org")
    create_member(1, org, ClientStatusChoices.STATUS_EXPIRED)
    ClientFactory(user_id=2).get_or_create_client(name="u2")
    ClientFactory(user_id=2).get_client().set_status(ClientStatusChoices.STATUS_EXPIRED)

    org.set_status_to_members(ClientStatusChoices.STATUS_ACTIVE)

    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_EXPIRED
