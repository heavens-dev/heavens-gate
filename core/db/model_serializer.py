from datetime import datetime
from typing import Any, Optional, Union

from pydantic import (BaseModel, ConfigDict, Field, field_validator,
                      model_validator)

from core.db.enums import (ClientStatusChoices, NotificationKindChoices,
                           NotificationStatusChoices, PeerStatusChoices,
                           ProtocolType, SubscriptionType)
from core.db.models import OrganizationModel, PeerModel
from core.utils.date_utils import utcnow


class User(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: Union[int, str]
    name: str
    status: ClientStatusChoices
    registered_at: datetime
    subscription_type: Optional[SubscriptionType] = Field(default=None)
    subscription_expiry: Optional[datetime] = Field(default=None)

    @field_validator("organization_id", mode="before")
    @classmethod
    def validate_organization_id(cls, value: Any) -> Any:
        """Coerce a peewee FK object to its id when reading from attributes."""
        if isinstance(value, OrganizationModel):
            return value.id
        return value

    vless_sub_token: Optional[str] = Field(default=None)

    remnawave_user_uuid: Optional[str] = Field(default=None)

    organization_id: Optional[int] = Field(default=None)


class Organization(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    org_id: int = Field(alias="id")
    name: str
    subscription_expiry: Optional[datetime] = Field(default=None)
    registered_at: datetime


class BasePeer(BaseModel):
    """
    Base class for peer-related models that inherits from BaseModel.
    This class represents the fundamental structure for peer entities in the system,
    containing common attributes for peer identification and status tracking.

    Attributes:
        id (int): The unique identifier for the peer.
        user_id (Union[int, str]): The identifier of the user associated with this peer.
        peer_id (int, optional): The identifier for the peer.
        Automatically sets to `id` if not provided.
        name (str): The name or identifier for the peer.
        type (ProtocolType): The protocol type of the peer.
        status (PeerStatusChoices): The current status of the peer.
        Defaults to None.

    Note:
        This class uses Pydantic's ConfigDict with from_attributes=True to enable
        ORM mode for database model integration.
        Also, the populate_by_name parameter is set to True to populate the model
        fields using the attribute names.
    """
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field()
    user_id: Union[int, str] = Field()
    peer_id: Optional[int] = Field(default=None)
    """`peer_id` is the real id of the peer from Peers table, not local from it's table"""

    name: str = Field()
    type: ProtocolType = Field()
    status: PeerStatusChoices = Field()
    last_connected_at: Optional[datetime] = Field(default=None)
    """Timestamp for the last successful connection check event."""

    @model_validator(mode="before")
    @classmethod
    def apply_peer_fields(cls, data):
        if not isinstance(data, (dict, PeerModel)):
            if hasattr(data, "peer") and issubclass(data.peer.__class__, PeerModel):
                data.user_id = data.peer.user_id
                data.name = data.peer.name
                data.type = data.peer.type
                data.status = data.peer.status
                data.last_connected_at = data.peer.last_connected_at
        return data

    def model_post_init(self, __context: Any) -> None:
        # Ensure that the peer_id is set to the id if not provided
        self.peer_id = self.peer_id or self.id

class WireguardPeer(BasePeer):
    """
    A data model representing a Wireguard peer configuration.
    This class extends BasePeer and includes both standard Wireguard fields and
    Amnezia-specific customizations for peer configuration.

    Attributes:
        public_key (str): The public key used for peer identification and encryption
        private_key (str): The private key used for encryption/decryption
        preshared_key (str): Pre-shared key for additional security
        shared_ips (str): IP addresses allocated to this peer
        is_amnezia (bool): Flag indicating if this peer uses Amnezia-specific features
        Jc (Optional[int]): Current jitter value for Amnezia protocol
        Jmin (Optional[int]): Minimum jitter value for Amnezia protocol
        Jmax (Optional[int]): Maximum jitter value for Amnezia protocol
    """

    # Wireguard fields
    public_key: str
    private_key: str
    preshared_key: str
    shared_ips: str

    # AmneziaWG-specific fields
    is_amnezia: bool
    Jc: Optional[int] = Field(default=None)
    Jmin: Optional[int] = Field(default=None)
    Jmax: Optional[int] = Field(default=None)

class XrayPeer(BasePeer):
    """A data model representing an XRay peer configuration.
    This class extends BasePeer and defines the structure for XRay peer data,
    including inbound connection identification and flow information.

    Attributes:
        inbound_id (int): The unique identifier for the inbound connection.
        flow (str): The flow configuration string for the XRay peer.
    """

    # Xray fields
    inbound_id: int
    flow: str
    hash_id: str
    """Unique hash ID for the peer, used for identification in Xray. Generated as a URL-safe token."""


class Notification(BaseModel):
    """A data model representing a notification entity.
    This class defines the structure for notification data, including its kind,
    subject, status, and timing information.

    Attributes:
        kind (NotificationKindChoices): Type of notification.
        subject_id (int): Identifier of the subject associated with this notification.
        status (NotificationStatusChoices): Current status of the notification.
        threshold (int): Initial days before expiry when this notification fires.
        fire_at (datetime): Timestamp when the notification is scheduled to fire.
        expiry_date (datetime): Subscription expiry date this notification is planned for.
        created_at (datetime): Timestamp when the notification was planned.
    """
    model_config = ConfigDict(from_attributes=True)

    kind: NotificationKindChoices
    subject_id: int
    status: NotificationStatusChoices = Field(default=NotificationStatusChoices.STATUS_PENDING)
    threshold: int
    """Initial days before expiry when this notification fires.
    Value of 0 means the block notification at the time of expiry.
    1 means the notification will fire 1 day before expiry, and so on."""
    fire_at: datetime
    expiry_date: datetime
    """Subscription expiry this row was planned for."""
    created_at: datetime = Field(default_factory=utcnow)

    @field_validator("subject_id", mode="before")
    @classmethod
    def validate_subject_id(cls, value: Any) -> Any:
        """Coerce a peewee FK object to its id when reading from attributes."""
        if hasattr(value, "user_id"):
            return value.user_id
        return value
