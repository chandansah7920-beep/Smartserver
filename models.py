from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy


# =================================================
# DATABASE OBJECT
# =================================================

db = SQLAlchemy()


# =================================================
# UTC TIME FUNCTION
# =================================================

def utc_now():
    """
    Return the current UTC date and time.

    UTC is used internally so the application can
    safely support multiple cities/time zones later.
    """

    return datetime.now(timezone.utc)


# =================================================
# USER MODEL
# =================================================

class User(UserMixin, db.Model):

    __tablename__ = "users"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    full_name = db.Column(
        db.String(120),
        nullable=False
    )

    email = db.Column(
        db.String(180),
        unique=True,
        nullable=False,
        index=True
    )

    password_hash = db.Column(
        db.String(255),
        nullable=False
    )

    # customer / owner / ngo / admin / chef / delivery_partner
    role = db.Column(
        db.String(20),
        nullable=False,
        default="customer",
        index=True
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    # Amount that SmartServer must add to the customer's next food order
    # after a table was not properly released.
    food_surcharge_amount = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    # =============================================
    # RELATIONSHIPS
    # =============================================

    owned_restaurants = db.relationship(
        "Restaurant",
        back_populates="owner",
        foreign_keys="Restaurant.owner_id",
        lazy=True,
        cascade="all, delete-orphan"
    )

    chef_assignments = db.relationship(
        "ChefAssignment",
        back_populates="user",
        lazy=True,
        cascade="all, delete-orphan"
    )

    delivery_partner_assignments = db.relationship(
        "DeliveryPartnerAssignment",
        back_populates="user",
        lazy=True,
        cascade="all, delete-orphan"
    )

    reservations = db.relationship(
        "Reservation",
        back_populates="customer",
        foreign_keys="Reservation.customer_id",
        lazy=True
    )

    organization = db.relationship(
        "Organization",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan"
    )


# =================================================
# RESTAURANT MODEL
# =================================================

class Restaurant(db.Model):

    __tablename__ = "restaurants"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    name = db.Column(
        db.String(160),
        nullable=False,
        index=True
    )

    description = db.Column(
        db.Text,
        default=""
    )

    city = db.Column(
        db.String(100),
        nullable=False,
        index=True
    )

    address = db.Column(
        db.String(255),
        nullable=False
    )

    # Google Maps location submitted by the owner at initial restaurant creation.
    # Admin verification must use this exact submitted link as evidence.
    owner_submitted_maps_url = db.Column(
        db.String(1000),
        nullable=True
    )

    phone = db.Column(
        db.String(30),
        default=""
    )

    # Owner's personal mobile number shown only to platform administrators
    # during restaurant application review. Separate from restaurant phone.
    owner_mobile = db.Column(
        db.String(30),
        nullable=True
    )

    # Owner's current residential/hostel address used for the optional
    # administrator manual identity/address verification step. This is kept
    # separate from the restaurant address because the two addresses may differ.
    owner_current_address = db.Column(
        db.String(500),
        nullable=True
    )

    owner_address_verification_status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    owner_address_verified_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    owner_address_verified_by_admin_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    owner_address_verified_text = db.Column(
        db.String(500),
        nullable=True
    )

    cuisine = db.Column(
        db.String(120),
        default=""
    )

    image_url = db.Column(
        db.String(500),
        default=""
    )

    # =============================================
    # ADMIN APPROVAL
    # =============================================

    approved = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        index=True
    )

    # =============================================
    # RESERVATION SETTINGS
    # =============================================

    arrival_grace_minutes = db.Column(
        db.Integer,
        nullable=False,
        default=10
    )

    # =============================================
    # SMARTSERVER MARKETPLACE SETTINGS
    # =============================================

    commission_percent = db.Column(
        db.Numeric(5, 2),
        nullable=False,
        default=2.50
    )

    # Admin-controlled policy: when enabled, eligible customer extra charges
    # collected by the restaurant are included in the owner→admin daily payout.
    admin_charge_collection_enabled = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    release_fine_amount = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    # Owner-controlled restaurant operating window. Existing restaurants
    # default to 00:00-23:59 so this feature does not unexpectedly close them.
    opening_time = db.Column(
        db.String(5),
        nullable=False,
        default="00:00"
    )

    closing_time = db.Column(
        db.String(5),
        nullable=False,
        default="23:59"
    )

    payment_account_verified = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    provider_account_id = db.Column(
        db.String(200),
        nullable=True,
        unique=True,
        index=True
    )

    payment_account_status = db.Column(
        db.String(30),
        nullable=False,
        default="NOT_STARTED",
        index=True
    )

    # Google Maps / delivery configuration. Existing restaurants remain
    # usable; these fields are only required for restaurant-delivery orders.
    latitude = db.Column(
        db.Numeric(10, 7),
        nullable=True
    )

    longitude = db.Column(
        db.Numeric(10, 7),
        nullable=True
    )

    map_verification_status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    map_verified_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    map_verified_by_admin_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    map_verified_place_id = db.Column(
        db.String(255),
        nullable=True
    )

    map_verified_address = db.Column(
        db.String(500),
        nullable=True
    )

    map_verification_evidence_url = db.Column(
        db.String(1000),
        nullable=True
    )

    map_verification_note = db.Column(
        db.Text,
        nullable=True
    )

    delivery_charge_per_km = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    # =============================================
    # RELATIONSHIPS
    # =============================================

    owner = db.relationship(
        "User",
        back_populates="owned_restaurants",
        foreign_keys=[owner_id]
    )

    menu_items = db.relationship(
        "MenuItem",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    tables = db.relationship(
        "RestaurantTable",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    reservations = db.relationship(
        "Reservation",
        back_populates="restaurant",
        lazy=True
    )

    donations = db.relationship(
        "Donation",
        back_populates="restaurant",
        lazy=True
    )

    chef_assignments = db.relationship(
        "ChefAssignment",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    delivery_partner_assignments = db.relationship(
        "DeliveryPartnerAssignment",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    settlements = db.relationship(
        "RestaurantSettlement",
        back_populates="restaurant",
        lazy=True
    )

    photos = db.relationship(
        "RestaurantPhoto",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    reviews = db.relationship(
        "RestaurantReview",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )

    platform_collaborations = db.relationship(
        "RestaurantPlatformCollaboration",
        back_populates="restaurant",
        lazy=True,
        cascade="all, delete-orphan"
    )


# =================================================
# RESTAURANT PROFILE CHANGE REQUEST MODEL
# =================================================

class RestaurantProfileChange(db.Model):

    __tablename__ = "restaurant_profile_change_requests"

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    name = db.Column(db.String(160), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    address = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(30), default="")
    cuisine = db.Column(db.String(120), default="")
    description = db.Column(db.Text, default="")
    image_url = db.Column(db.String(500), default="")
    owner_note = db.Column(db.Text, default="")
    status = db.Column(db.String(30), nullable=False, default="PENDING", index=True)
    admin_note = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    reviewed_by_admin_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    restaurant = db.relationship("Restaurant", foreign_keys=[restaurant_id])
    owner = db.relationship("User", foreign_keys=[owner_id])


# =================================================
# RESTAURANT PLATFORM COLLABORATION MODEL
# =================================================

class RestaurantPlatformCollaboration(db.Model):

    __tablename__ = "restaurant_platform_collaborations"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    platform = db.Column(
        db.String(40),
        nullable=False,
        index=True
    )

    relationship_status = db.Column(
        db.String(40),
        nullable=False,
        default="NOT_PARTNERED"
    )

    notes = db.Column(
        db.Text,
        default=""
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="platform_collaborations"
    )


# =================================================
# CHEF ASSIGNMENT MODEL
# =================================================

class ChefAssignment(db.Model):

    __tablename__ = "chef_assignments"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    # PENDING / APPROVED / REJECTED / SUSPENDED
    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    approved_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    experience_years = db.Column(
        db.Numeric(4, 1),
        nullable=False,
        default=0.0
    )

    qualification = db.Column(
        db.String(180),
        nullable=False,
        default=""
    )

    contact_number = db.Column(
        db.String(30),
        nullable=False,
        default=""
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="chef_assignments"
    )

    user = db.relationship(
        "User",
        back_populates="chef_assignments"
    )



# =================================================
# DELIVERY PARTNER ASSIGNMENT MODEL
# =================================================

class DeliveryPartnerAssignment(db.Model):

    __tablename__ = "delivery_partner_assignments"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    # PENDING / APPROVED / REJECTED / SUSPENDED
    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    contact_number = db.Column(
        db.String(30),
        nullable=False,
        default=""
    )

    vehicle_type = db.Column(
        db.String(80),
        nullable=False,
        default=""
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    approved_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="delivery_partner_assignments"
    )

    user = db.relationship(
        "User",
        back_populates="delivery_partner_assignments"
    )


# =================================================
# MENU ITEM MODEL
# =================================================

class MenuItem(db.Model):

    __tablename__ = "menu_items"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    name = db.Column(
        db.String(160),
        nullable=False
    )

    description = db.Column(
        db.Text,
        default=""
    )

    price = db.Column(
        db.Numeric(10, 2),
        nullable=False
    )

    category = db.Column(
        db.String(80),
        default="General"
    )

    # Owner-defined customer-facing menu compartment, e.g. Breakfast, Snacks,
    # Lunch, Dinner, or any custom section name chosen by the owner.
    compartment = db.Column(
        db.String(100),
        nullable=False,
        default="General"
    )

    available = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    image_url = db.Column(
        db.String(500),
        default=""
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="menu_items"
    )

    orders = db.relationship(
        "Order",
        back_populates="menu_item",
        lazy=True
    )


# =================================================
# RESTAURANT TABLE MODEL
# =================================================

class RestaurantTable(db.Model):

    __tablename__ = "restaurant_tables"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    table_name = db.Column(
        db.String(50),
        nullable=False
    )

    capacity = db.Column(
        db.Integer,
        nullable=False
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    availability_mode = db.Column(
        db.String(20),
        nullable=False,
        default="REGULAR"
    )

    section_name = db.Column(
        db.String(100),
        nullable=False,
        default=""
    )

    section_start_time = db.Column(
        db.String(5),
        nullable=True
    )

    section_end_time = db.Column(
        db.String(5),
        nullable=True
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="tables"
    )

    reservations = db.relationship(
        "Reservation",
        back_populates="table",
        lazy=True
    )

    __table_args__ = (

        db.UniqueConstraint(
            "restaurant_id",
            "table_name",
            name="unique_restaurant_table_name"
        ),

    )


# =================================================
# RESERVATION MODEL
# =================================================

class Reservation(db.Model):

    __tablename__ = "reservations"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    reservation_code = db.Column(
        db.String(30),
        unique=True,
        nullable=False,
        index=True
    )

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    table_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurant_tables.id"),
        nullable=False,
        index=True
    )

    booking_time = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True
    )

    people = db.Column(
        db.Integer,
        nullable=False
    )

    # PENDING_PAYMENT
    # CONFIRMED
    # CHECKED_IN
    # NO_SHOW
    # CANCELLED
    # REFUNDED

    state = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING_PAYMENT",
        index=True
    )

    arrival_deadline = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True
    )

    checked_in_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    release_status = db.Column(
        db.String(30),
        nullable=False,
        default="NOT_RELEASED"
    )

    released_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    release_fine_amount = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    release_fine_paid = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    arrival_extension_minutes = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    arrival_extension_fee = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    # DINE_IN preserves the existing reservation/check-in workflow.
    # TAKEAWAY is a food-only order that uses an internal virtual table so
    # existing foreign-key relationships remain intact.
    order_type = db.Column(
        db.String(20),
        nullable=False,
        default="DINE_IN",
        index=True
    )

    takeaway_method = db.Column(
        db.String(30),
        nullable=True,
        index=True
    )

    customer_location_text = db.Column(
        db.String(500),
        nullable=True
    )

    customer_latitude = db.Column(
        db.Numeric(10, 7),
        nullable=True
    )

    customer_longitude = db.Column(
        db.Numeric(10, 7),
        nullable=True
    )

    route_distance_km = db.Column(
        db.Numeric(10, 3),
        nullable=True
    )

    delivery_charge_amount = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    fulfillment_status = db.Column(
        db.String(40),
        nullable=False,
        default="NOT_APPLICABLE",
        index=True
    )

    fulfillment_otp_hash = db.Column(
        db.String(128),
        nullable=True
    )

    fulfillment_otp_sent_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    handoff_verified_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    customer_received_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    delivery_partner_user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    delivery_partner = db.relationship(
        "User",
        foreign_keys=[delivery_partner_user_id]
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    # =============================================
    # RELATIONSHIPS
    # =============================================

    customer = db.relationship(
        "User",
        back_populates="reservations",
        foreign_keys=[customer_id]
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="reservations"
    )

    table = db.relationship(
        "RestaurantTable",
        back_populates="reservations"
    )

    orders = db.relationship(
        "Order",
        back_populates="reservation",
        lazy=True,
        cascade="all, delete-orphan"
    )

    payment = db.relationship(
        "Payment",
        back_populates="reservation",
        uselist=False,
        cascade="all, delete-orphan"
    )

    donation = db.relationship(
        "Donation",
        back_populates="reservation",
        uselist=False
    )

    arrival_extensions = db.relationship(
        "ArrivalExtension",
        back_populates="reservation",
        lazy=True,
        cascade="all, delete-orphan"
    )

    restaurant_review = db.relationship(
        "RestaurantReview",
        back_populates="reservation",
        uselist=False,
        cascade="all, delete-orphan"
    )

    smartserver_review = db.relationship(
        "SmartServerReview",
        back_populates="reservation",
        uselist=False,
        cascade="all, delete-orphan"
    )


# =================================================
# RESTAURANT PHOTO MODEL
# =================================================

class RestaurantPhoto(db.Model):

    __tablename__ = "restaurant_photos"

    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    image_url = db.Column(db.String(500), nullable=False)
    caption = db.Column(db.String(180), default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    restaurant = db.relationship("Restaurant", back_populates="photos")


# =================================================
# ARRIVAL EXTENSION MODEL
# =================================================

class ArrivalExtension(db.Model):

    __tablename__ = "arrival_extensions"

    id = db.Column(db.Integer, primary_key=True)
    reservation_id = db.Column(db.Integer, db.ForeignKey("reservations.id"), nullable=False, index=True)
    extension_number = db.Column(db.Integer, nullable=False)
    minutes_added = db.Column(db.Integer, nullable=False, default=5)
    fee_amount = db.Column(db.Numeric(10, 2), nullable=False)
    provider = db.Column(db.String(80), nullable=False, default="DEMO")
    provider_reference = db.Column(db.String(255), nullable=False, unique=True, index=True)
    gateway_order_id = db.Column(db.String(255), nullable=True, unique=True, index=True)
    gateway_payment_id = db.Column(db.String(255), nullable=True, unique=True, index=True)
    state = db.Column(db.String(30), nullable=False, default="PENDING")
    verified = db.Column(db.Boolean, nullable=False, default=False)
    paid_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    reservation = db.relationship("Reservation", back_populates="arrival_extensions")


# =================================================
# REVIEW MODELS
# =================================================

class RestaurantReview(db.Model):

    __tablename__ = "restaurant_reviews"

    id = db.Column(db.Integer, primary_key=True)
    reservation_id = db.Column(db.Integer, db.ForeignKey("reservations.id"), nullable=False, unique=True, index=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurants.id"), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    reservation = db.relationship("Reservation", back_populates="restaurant_review")
    restaurant = db.relationship("Restaurant", back_populates="reviews")
    customer = db.relationship("User")


class SmartServerReview(db.Model):

    __tablename__ = "smartserver_reviews"

    id = db.Column(db.Integer, primary_key=True)
    reservation_id = db.Column(db.Integer, db.ForeignKey("reservations.id"), nullable=False, unique=True, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    reservation = db.relationship("Reservation", back_populates="smartserver_review")
    customer = db.relationship("User")


# =================================================
# ORDER MODEL
# =================================================

class Order(db.Model):

    __tablename__ = "orders"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    reservation_id = db.Column(
        db.Integer,
        db.ForeignKey("reservations.id"),
        nullable=False,
        index=True
    )

    menu_item_id = db.Column(
        db.Integer,
        db.ForeignKey("menu_items.id"),
        nullable=False,
        index=True
    )

    quantity = db.Column(
        db.Integer,
        nullable=False
    )

    unit_price = db.Column(
        db.Numeric(10, 2),
        nullable=False
    )

    # PENDING
    # CONFIRMED
    # PREPARING
    # PACKED
    # SERVED
    # CANCELLED

    state = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    packed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    handled_by_chef_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    handled_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    handled_by_chef = db.relationship(
        "User",
        foreign_keys=[handled_by_chef_id]
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    reservation = db.relationship(
        "Reservation",
        back_populates="orders"
    )

    menu_item = db.relationship(
        "MenuItem",
        back_populates="orders"
    )

    status_history = db.relationship(
        "OrderStatusHistory",
        back_populates="order",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="OrderStatusHistory.changed_at.asc()"
    )


# =================================================
# ORDER STATUS / CHEF HISTORY
# =================================================

class OrderStatusHistory(db.Model):

    __tablename__ = "order_status_history"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id"),
        nullable=False,
        index=True
    )

    from_state = db.Column(
        db.String(30),
        nullable=True
    )

    to_state = db.Column(
        db.String(30),
        nullable=False
    )

    changed_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    changed_by_role = db.Column(
        db.String(30),
        nullable=True
    )

    action = db.Column(
        db.String(40),
        nullable=False,
        default="STATUS_CHANGED"
    )

    changed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True
    )

    note = db.Column(
        db.String(255),
        nullable=True
    )

    order = db.relationship(
        "Order",
        back_populates="status_history"
    )

    changed_by_user = db.relationship(
        "User",
        foreign_keys=[changed_by_user_id]
    )


# =================================================
# PAYMENT MODEL
# =================================================

class Payment(db.Model):

    __tablename__ = "payments"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    reservation_id = db.Column(
        db.Integer,
        db.ForeignKey("reservations.id"),
        nullable=False,
        unique=True,
        index=True
    )

    gross_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    # Extra customer food charge caused by a previous unreleased table.
    # This is charged once on the next successful food payment.
    surcharge_amount = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    currency = db.Column(
        db.String(10),
        nullable=False,
        default="INR"
    )

    commission_percent = db.Column(
        db.Numeric(5, 2),
        nullable=False,
        default=2.50
    )

    platform_commission = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=0.00
    )

    restaurant_gross_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=0.00
    )

    restaurant_net_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=0.00
    )

    provider = db.Column(
        db.String(80),
        nullable=False
    )

    provider_reference = db.Column(
        db.String(200),
        unique=True,
        nullable=False,
        index=True
    )

    gateway_order_id = db.Column(
        db.String(255),
        nullable=True,
        unique=True,
        index=True
    )

    gateway_payment_id = db.Column(
        db.String(255),
        nullable=True,
        unique=True,
        index=True
    )

    gateway_signature = db.Column(
        db.String(500),
        nullable=True
    )

    # PENDING
    # CREATED
    # AUTHORIZED
    # PAID
    # FAILED
    # REFUNDED
    # PARTIALLY_REFUNDED

    state = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True
    )

    verified = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True
    )

    webhook_verified = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    last_gateway_event = db.Column(
        db.String(120),
        nullable=True
    )

    last_gateway_event_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    refunded_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=0.00
    )

    refund_reference = db.Column(
        db.String(255),
        nullable=True,
        unique=True
    )

    refunded_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    paid_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )

    reservation = db.relationship(
        "Reservation",
        back_populates="payment"
    )

    settlement = db.relationship(
        "RestaurantSettlement",
        back_populates="payment",
        uselist=False
    )


# =================================================
# RESTAURANT SETTLEMENT MODEL
# =================================================

class RestaurantSettlement(db.Model):

    __tablename__ = "restaurant_settlements"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id"),
        nullable=False,
        unique=True,
        index=True
    )

    gross_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    platform_commission = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=0.00
    )

    net_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    # NOT_READY
    # PENDING
    # PROCESSING
    # PAID
    # FAILED
    # CANCELLED

    status = db.Column(
        db.String(30),
        nullable=False,
        default="NOT_READY",
        index=True
    )

    provider_transfer_id = db.Column(
        db.String(255),
        nullable=True,
        unique=True,
        index=True
    )

    provider = db.Column(
        db.String(80),
        nullable=False,
        default="DEMO"
    )

    failure_reason = db.Column(
        db.Text,
        nullable=True
    )

    scheduled_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    paid_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="settlements"
    )

    payment = db.relationship(
        "Payment",
        back_populates="settlement"
    )


# =================================================
# RESTAURANT COMMISSION PAYOUT MODEL
# =================================================

class CommissionPayout(db.Model):

    __tablename__ = "commission_payouts"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    business_date = db.Column(
        db.Date,
        nullable=False,
        index=True
    )

    amount = db.Column(
        db.Numeric(12, 2),
        nullable=False
    )

    currency = db.Column(
        db.String(10),
        nullable=False,
        default="INR"
    )

    provider = db.Column(
        db.String(80),
        nullable=False,
        default="RAZORPAY"
    )

    provider_reference = db.Column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True
    )

    gateway_order_id = db.Column(
        db.String(255),
        nullable=True,
        unique=True,
        index=True
    )

    gateway_payment_id = db.Column(
        db.String(255),
        nullable=True,
        unique=True,
        index=True
    )

    # CREATED / PROCESSING / PAID / FAILED / CANCELLED
    status = db.Column(
        db.String(30),
        nullable=False,
        default="CREATED",
        index=True
    )

    failure_reason = db.Column(
        db.Text,
        nullable=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    paid_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )

    restaurant = db.relationship(
        "Restaurant",
        backref=db.backref("commission_payouts", lazy=True)
    )

    owner = db.relationship(
        "User",
        backref=db.backref("commission_payouts", lazy=True)
    )


# =================================================
# IN-APP NOTIFICATION MODEL
# =================================================

class Notification(db.Model):

    __tablename__ = "notifications"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        index=True
    )

    title = db.Column(
        db.String(180),
        nullable=False
    )

    message = db.Column(
        db.Text,
        nullable=False
    )

    category = db.Column(
        db.String(50),
        nullable=False,
        default="GENERAL"
    )

    is_read = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    user = db.relationship(
        "User",
        backref=db.backref("notifications", lazy=True, cascade="all, delete-orphan")
    )


# =================================================
# ORGANIZATION MODEL
# =================================================

class Organization(db.Model):

    __tablename__ = "organizations"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False,
        unique=True,
        index=True
    )

    name = db.Column(
        db.String(180),
        nullable=False
    )

    description = db.Column(
        db.Text,
        default=""
    )

    city = db.Column(
        db.String(100),
        nullable=False,
        index=True
    )

    address = db.Column(
        db.String(255),
        nullable=False
    )

    phone = db.Column(
        db.String(30),
        default=""
    )

    contact_person = db.Column(
        db.String(120),
        default=""
    )

    approved = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    # ₹50 penalty for each donation marked not collected.
    # NGO claims are blocked until the outstanding amount is paid.
    ngo_penalty_due = db.Column(
        db.Numeric(10, 2),
        nullable=False,
        default=0.00
    )

    ngo_penalty_order_id = db.Column(
        db.String(255),
        nullable=True
    )

    ngo_penalty_payment_id = db.Column(
        db.String(255),
        nullable=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    user = db.relationship(
        "User",
        back_populates="organization"
    )

    donations = db.relationship(
        "Donation",
        back_populates="organization",
        lazy=True
    )


# =================================================
# DONATION MODEL
# =================================================

class Donation(db.Model):

    __tablename__ = "donations"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    reservation_id = db.Column(
        db.Integer,
        db.ForeignKey("reservations.id"),
        nullable=True,
        index=True
    )

    organization_id = db.Column(
        db.Integer,
        db.ForeignKey("organizations.id"),
        nullable=True,
        index=True
    )

    description = db.Column(
        db.Text,
        nullable=False
    )

    quantity_text = db.Column(
        db.String(160),
        nullable=False
    )

    # AVAILABLE
    # CLAIMED
    # COLLECTED
    # CANCELLED
    # MISSED (claimed by an NGO but not collected)

    status = db.Column(
        db.String(30),
        nullable=False,
        default="AVAILABLE",
        index=True
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    claimed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    collected_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    no_show_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    collection_start_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True
    )

    collection_end_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True
    )

    expired_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    reoffer_count = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    restaurant = db.relationship(
        "Restaurant",
        back_populates="donations"
    )

    reservation = db.relationship(
        "Reservation",
        back_populates="donation"
    )

    organization = db.relationship(
        "Organization",
        back_populates="donations"
    )


# =================================================
# DONATION REMOVAL / EXPIRY HISTORY
# =================================================

class DonationRemovalHistory(db.Model):

    __tablename__ = "donation_removal_history"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    donation_id = db.Column(
        db.Integer,
        db.ForeignKey("donations.id"),
        nullable=False,
        index=True
    )

    restaurant_id = db.Column(
        db.Integer,
        db.ForeignKey("restaurants.id"),
        nullable=False,
        index=True
    )

    removed_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    reason = db.Column(
        db.String(120),
        nullable=False
    )

    collection_start_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    collection_end_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )

    removed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True
    )

    donation = db.relationship("Donation", backref=db.backref("removal_history", lazy=True))
    restaurant = db.relationship("Restaurant")
    removed_by_user = db.relationship("User", foreign_keys=[removed_by_user_id])


# =================================================
# PAYMENT WEBHOOK EVENT MODEL
# =================================================

class PaymentWebhookEvent(db.Model):

    __tablename__ = "payment_webhook_events"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    provider = db.Column(
        db.String(80),
        nullable=False,
        index=True
    )

    event_id = db.Column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True
    )

    event_type = db.Column(
        db.String(150),
        nullable=False,
        index=True
    )

    gateway_payment_id = db.Column(
        db.String(255),
        nullable=True,
        index=True
    )

    gateway_order_id = db.Column(
        db.String(255),
        nullable=True,
        index=True
    )

    processed = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True
    )

    payload = db.Column(
        db.Text,
        nullable=True
    )

    received_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    processed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True
    )