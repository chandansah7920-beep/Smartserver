import uuid
import secrets
import os
import hmac
import hashlib
import json
import re
import urllib.parse
import urllib.request
import math

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Flask,
    render_template,
    redirect,
    url_for,
    flash,
    request,
    abort,
    session,
    send_from_directory,
    render_template_string
)

from flask_login import (
    LoginManager,
    login_user,
    logout_user,
    login_required,
    current_user
)

from werkzeug.utils import secure_filename

from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)

from sqlalchemy import func, inspect, text, or_
from sqlalchemy.exc import IntegrityError

from config import get_config

from models import (
    db,
    User,
    Restaurant,
    MenuItem,
    RestaurantTable,
    Reservation,
    Order,
    OrderStatusHistory,
    Payment,
    RestaurantSettlement,
    CommissionPayout,
    Notification,
    Organization,
    Donation,
    DonationRemovalHistory,
    PaymentWebhookEvent,
    ChefAssignment,
    DeliveryPartnerAssignment,
    RestaurantPhoto,
    ArrivalExtension,
    RestaurantReview,
    RestaurantPlatformCollaboration,
    RestaurantProfileChange,
    SmartServerReview,
    utc_now
)


# =================================================
# APPLICATION CREATION
# =================================================

def create_app():

    app = Flask(__name__)

    # =================================================
    # CONFIGURATION
    # =================================================

    app.config.from_mapping(
        get_config()
    )

    # =================================================
    # PAYMENT CONFIGURATION
    # =================================================
    # get_config() is the single source of truth for
    # payment credentials. Do not use setdefault() here:
    # Flask already contains the values returned by get_config().
    #
    # This also prevents an older environment/config value
    # from silently overriding the current .env configuration.

    app.config["PAYMENT_PROVIDER"] = str(
        app.config.get("PAYMENT_PROVIDER", "DEMO")
    ).strip().upper()

    app.config["RAZORPAY_KEY_ID"] = str(
        app.config.get("RAZORPAY_KEY_ID", "")
        or ""
    ).strip()

    app.config["RAZORPAY_KEY_SECRET"] = str(
        app.config.get("RAZORPAY_KEY_SECRET", "")
        or ""
    ).strip()

    # =================================================
    # GOOGLE MAPS CONFIGURATION
    # =================================================
    # Keep GOOGLE_MAPS_API_KEY close to the existing payment
    # configuration so the automatic restaurant verification and
    # delivery-distance helpers read one consistent value.
    app.config["GOOGLE_MAPS_API_KEY"] = str(
        os.environ.get("GOOGLE_MAPS_API_KEY", "")
        or app.config.get("GOOGLE_MAPS_API_KEY", "")
        or ""
    ).strip()

    app.config["RAZORPAY_WEBHOOK_SECRET"] = str(
        app.config.get("RAZORPAY_WEBHOOK_SECRET", "")
        or ""
    ).strip()

    app.config["RAZORPAY_THEME_COLOR"] = str(
        app.config.get("RAZORPAY_THEME_COLOR", "#00e5ff")
        or "#00e5ff"
    ).strip()

    if app.config["PAYMENT_PROVIDER"] not in {
        "DEMO",
        "RAZORPAY",
        "CASHFREE",
        "PHONEPE",
    }:
        app.config["PAYMENT_PROVIDER"] = "DEMO"

    app.config.setdefault(
        "MIN_ARRIVAL_GRACE_MINUTES",
        10
    )

    app.config.setdefault(
        "ADMIN_EMAIL",
        "admin@smartserver.local"
    )

    app.config.setdefault(
        "ADMIN_PASSWORD",
        "ChangeMe123!"
    )

    app.config.setdefault(
        "DEFAULT_COMMISSION_PERCENT",
        Decimal("2.50")
    )

    app.config["DEFAULT_COMMISSION_PERCENT"] = Decimal("2.50")
    app.config.setdefault("MAX_UPLOAD_SIZE", 8 * 1024 * 1024)
    app.config["MAX_CONTENT_LENGTH"] = app.config.get("MAX_UPLOAD_SIZE", 8 * 1024 * 1024)

    db.init_app(app)

    BUSINESS_TIMEZONE = timezone(timedelta(hours=5, minutes=30))

    @app.template_filter("ist_datetime")
    def ist_datetime(value):
        if value is None:
            return "-"
        try:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(BUSINESS_TIMEZONE).strftime("%d %b %Y • %I:%M %p")
        except (AttributeError, ValueError, TypeError):
            return str(value)

    @app.template_filter("booking_reached")
    def booking_reached(value):
        if value is None:
            return False
        try:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return utc_now() >= value
        except (AttributeError, ValueError, TypeError):
            return False

    app.config["UPLOAD_FOLDER"] = os.path.join(
        app.root_path,
        "static",
        "uploads"
    )
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)


    # =================================================
    # LOGIN SYSTEM
    # =================================================

    login_manager = LoginManager()

    login_manager.login_view = "login"

    login_manager.login_message = (
        "Please login to access this page."
    )

    login_manager.init_app(app)


    @login_manager.user_loader
    def load_user(user_id):

        try:

            return db.session.get(
                User,
                int(user_id)
            )

        except (
            ValueError,
            TypeError
        ):

            return None


    # =================================================
    # RESTAURANT ACCESS SECURITY
    # =================================================

    def owner_restaurant_access_blocked(user):

        restaurants = (
            Restaurant.query
            .filter_by(
                owner_id=user.id,
                approved=True
            )
            .all()
        )

        return bool(restaurants) and not any(
            restaurant.active
            for restaurant in restaurants
        )


    def chef_restaurant_access_blocked(user):

        assignments = (
            ChefAssignment.query
            .filter_by(
                user_id=user.id,
                status="APPROVED"
            )
            .join(
                Restaurant,
                ChefAssignment.restaurant_id == Restaurant.id
            )
            .all()
        )

        return bool(assignments) and not any(
            assignment.restaurant.active
            and assignment.restaurant.approved
            for assignment in assignments
        )


    def organization_access_blocked(user):

        organization = (
            Organization.query
            .filter_by(
                user_id=user.id,
                approved=True
            )
            .first()
        )

        return organization is not None and not organization.active


    def organization_closed_message(organization_name):

        return (
            f'Your organization "{organization_name}" has been deactivated on SmartServer by the platform admin. '
            'Please contact the admin.'
        )


    def restaurant_closed_message(restaurant_name):

        return (
            f'Your restaurant "{restaurant_name}" has been closed on SmartServer by the platform admin. '
            'Please contact the admin.'
        )


    # =================================================
    # OWNER ADDRESS / DELIVERY PARTNER HELPERS
    # =================================================

    def normalize_verification_address(value):
        """Normalize human-entered addresses for safe manual comparison."""
        text_value = str(value or "").strip().casefold()
        text_value = re.sub(r"[^a-z0-9\s,./-]", " ", text_value)
        text_value = re.sub(r"\s+", " ", text_value)
        return text_value.strip(" ,")


    def get_current_delivery_partner_assignment():
        """Return the active restaurant assignment for the logged-in delivery partner."""
        assignment = (
            DeliveryPartnerAssignment.query
            .filter_by(
                user_id=current_user.id,
                status="APPROVED"
            )
            .join(Restaurant, DeliveryPartnerAssignment.restaurant_id == Restaurant.id)
            .filter(
                Restaurant.active.is_(True),
                Restaurant.approved.is_(True)
            )
            .order_by(DeliveryPartnerAssignment.approved_at.desc())
            .first()
        )

        if assignment is None:
            abort(403)

        return assignment


    def parse_restaurant_time(value, fallback):
        try:
            return datetime.strptime(str(value or fallback), "%H:%M").time()
        except (TypeError, ValueError):
            return datetime.strptime(fallback, "%H:%M").time()


    def restaurant_open_status(restaurant, at_datetime=None):
        if at_datetime is None:
            at_datetime = utc_now()
        if at_datetime.tzinfo is None:
            at_datetime = at_datetime.replace(tzinfo=timezone.utc)
        local_dt = at_datetime.astimezone(BUSINESS_TIMEZONE)
        opening = parse_restaurant_time(getattr(restaurant, "opening_time", None), "00:00")
        closing = parse_restaurant_time(getattr(restaurant, "closing_time", None), "23:59")
        current = local_dt.time()
        if opening == closing:
            is_open = True
        elif opening < closing:
            is_open = opening <= current < closing
        else:
            is_open = current >= opening or current < closing
        if is_open:
            return True, f"Open now · {opening.strftime('%H:%M')} to {closing.strftime('%H:%M')}", opening, closing
        return False, f"Restaurant is closed now. Hours: {opening.strftime('%H:%M')} to {closing.strftime('%H:%M')}.", opening, closing


    # =================================================
    # ROLE SECURITY
    # =================================================

    def roles_required(*allowed_roles):

        def decorator(function):

            @wraps(function)
            @login_required
            def wrapper(*args, **kwargs):

                if not current_user.active:

                    abort(403)

                if current_user.role not in allowed_roles:

                    abort(403)

                if current_user.role == "ngo" and "ngo" in allowed_roles:
                    if organization_access_blocked(current_user):
                        organization = (
                            Organization.query
                            .filter_by(
                                user_id=current_user.id,
                                approved=True,
                                active=False
                            )
                            .first()
                        )
                        logout_user()
                        flash(
                            organization_closed_message(organization.name)
                            if organization
                            else "Your organization is currently inactive on SmartServer. Please contact the admin."
                        )
                        return redirect(url_for("login"))

                if current_user.role == "owner" and "owner" in allowed_roles:
                    if owner_restaurant_access_blocked(current_user):
                        restaurant = (
                            Restaurant.query
                            .filter_by(
                                owner_id=current_user.id,
                                approved=True,
                                active=False
                            )
                            .order_by(Restaurant.created_at.desc())
                            .first()
                        )
                        logout_user()
                        flash(
                            restaurant_closed_message(restaurant.name)
                            if restaurant
                            else "Your restaurant is currently closed on SmartServer. Please contact the admin."
                        )
                        return redirect(url_for("login"))

                if current_user.role == "chef" and "chef" in allowed_roles:
                    if chef_restaurant_access_blocked(current_user):
                        assignment = (
                            ChefAssignment.query
                            .filter_by(
                                user_id=current_user.id,
                                status="APPROVED"
                            )
                            .join(
                                Restaurant,
                                ChefAssignment.restaurant_id == Restaurant.id
                            )
                            .filter(Restaurant.active.is_(False))
                            .order_by(ChefAssignment.approved_at.desc())
                            .first()
                        )
                        logout_user()
                        flash(
                            restaurant_closed_message(assignment.restaurant.name)
                            if assignment and assignment.restaurant
                            else "Your restaurant is currently closed on SmartServer. Please contact the admin."
                        )
                        return redirect(url_for("chef_login"))

                return function(
                    *args,
                    **kwargs
                )

            return wrapper

        return decorator


    # =================================================
    # HELPER FUNCTIONS
    # =================================================

    def generate_reservation_code():

        return (
            "SS-"
            + secrets.token_hex(5).upper()
        )


    def generate_payment_reference():

        return (
            "PAY-"
            + uuid.uuid4().hex.upper()
        )


    def generate_settlement_reference():

        return (
            "SET-"
            + uuid.uuid4().hex.upper()
        )


    def parse_decimal(value):

        try:

            return Decimal(
                str(value)
            )

        except (
            InvalidOperation,
            ValueError,
            TypeError
        ):

            return None


    def money(value):

        return Decimal(
            str(value)
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )


    # =================================================
    # FILE / UPLOAD HELPERS
    # =================================================

    ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}

    # =================================================
    # TAKEAWAY / DELIVERY / GOOGLE MAPS HELPERS
    # =================================================

    def google_maps_api_key():
        """Return the configured Google Maps Platform key."""
        return str(
            app.config.get("GOOGLE_MAPS_API_KEY", "")
            or os.environ.get("GOOGLE_MAPS_API_KEY", "")
            or ""
        ).strip()


    def get_or_create_takeaway_table(restaurant):
        """Use one hidden internal table for food-only reservations.

        Reservation.table_id is intentionally kept intact so the existing
        database relationship does not have to be broken for takeaway orders.
        Customers never see this virtual table in the customer UI.
        """
        takeaway_table = (
            RestaurantTable.query
            .filter_by(
                restaurant_id=restaurant.id,
                table_name="__TAKEAWAY__"
            )
            .first()
        )

        if takeaway_table is None:
            takeaway_table = RestaurantTable(
                restaurant_id=restaurant.id,
                table_name="__TAKEAWAY__",
                capacity=1,
                active=False,
                availability_mode="REGULAR",
                section_name="",
                section_start_time=None,
                section_end_time=None
            )
            db.session.add(takeaway_table)
            db.session.flush()

        return takeaway_table


    def hash_fulfillment_otp(otp):
        return hashlib.sha256(
            str(otp).encode("utf-8")
        ).hexdigest()


    def generate_fulfillment_otp():
        return f"{secrets.randbelow(1000000):06d}"


    def create_takeaway_fulfillment(reservation):
        """Create the one-time customer handoff OTP after verified payment."""
        if reservation.order_type != "TAKEAWAY":
            return None

        if reservation.fulfillment_otp_hash:
            return None

        otp = generate_fulfillment_otp()
        reservation.fulfillment_otp_hash = hash_fulfillment_otp(otp)
        reservation.fulfillment_otp_sent_at = utc_now()

        if reservation.takeaway_method == "RESTAURANT_DELIVERY":
            reservation.fulfillment_status = "READY_FOR_DELIVERY"
            title = "Your SmartServer delivery OTP"
            message = (
                f"Your order {reservation.reservation_code} is being delivered by "
                f"the restaurant. Give OTP {otp} to the restaurant delivery person "
                "when your packed food is handed to you. After receiving the food, "
                "confirm receipt in your SmartServer dashboard."
            )
        else:
            reservation.fulfillment_status = "READY_FOR_PICKUP"
            title = "Your SmartServer pickup OTP"
            message = (
                f"Your order {reservation.reservation_code} is ready for restaurant "
                f"pickup. Show/give OTP {otp} to the chef or restaurant staff when "
                "you collect the packed food. After receiving the food, confirm "
                "receipt in your SmartServer dashboard."
            )

        create_notification(
            reservation.customer_id,
            title,
            message,
            category="ORDER_FULFILLMENT"
        )
        return otp


    def geocode_google_location(location_text):
        """Resolve an address or common Google Maps URL to coordinates."""
        raw_location = str(location_text or "").strip()

        # Google Maps URLs commonly contain @latitude,longitude or !3d/!4d
        # coordinate segments. Accepting those directly makes the customer
        # location field work when the user pastes a Maps pin URL.
        coordinate_patterns = [
            r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
            r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)",
            r"[?&]query=(-?\d+(?:\.\d+)?)[,%20]+(-?\d+(?:\.\d+)?)"
        ]
        for pattern in coordinate_patterns:
            match = re.search(pattern, raw_location)
            if match:
                latitude = Decimal(match.group(1))
                longitude = Decimal(match.group(2))
                if Decimal("-90") <= latitude <= Decimal("90") and Decimal("-180") <= longitude <= Decimal("180"):
                    return {
                        "latitude": latitude,
                        "longitude": longitude,
                        "formatted_address": raw_location
                    }

        api_key = google_maps_api_key()
        if not api_key:
            raise ValueError(
                "Google Maps API key is not configured. Set GOOGLE_MAPS_API_KEY."
            )

        query = urllib.parse.urlencode({
            "address": location_text,
            "key": api_key
        })
        url = "https://maps.googleapis.com/maps/api/geocode/json?" + query
        request_object = urllib.request.Request(
            url,
            headers={"User-Agent": "SmartServer/1.0"}
        )

        try:
            with urllib.request.urlopen(request_object, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise ValueError(
                "Google Maps could not be reached for location verification."
            ) from exc

        if payload.get("status") != "OK" or not payload.get("results"):
            raise ValueError(
                "Google Maps could not find the location you entered."
            )

        result = payload["results"][0]
        location = result.get("geometry", {}).get("location", {})
        latitude = location.get("lat")
        longitude = location.get("lng")

        if latitude is None or longitude is None:
            raise ValueError("Google Maps returned no usable coordinates for this location.")

        return {
            "latitude": Decimal(str(latitude)),
            "longitude": Decimal(str(longitude)),
            "formatted_address": result.get("formatted_address", location_text)
        }


    def google_routes_distance_km(origin_latitude, origin_longitude, destination_latitude, destination_longitude):
        """Return driving distance from Google Routes API in kilometers."""
        api_key = google_maps_api_key()
        if not api_key:
            raise ValueError(
                "Google Maps API key is not configured. Delivery distance cannot be calculated."
            )

        payload = {
            "origin": {
                "location": {
                    "latLng": {
                        "latitude": float(origin_latitude),
                        "longitude": float(origin_longitude)
                    }
                }
            },
            "destination": {
                "location": {
                    "latLng": {
                        "latitude": float(destination_latitude),
                        "longitude": float(destination_longitude)
                    }
                }
            },
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_AWARE"
        }

        request_object = urllib.request.Request(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": "routes.distanceMeters,routes.duration"
            }
        )

        try:
            with urllib.request.urlopen(request_object, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise ValueError(
                "Google Maps could not calculate the current driving route distance."
            ) from exc

        routes = result.get("routes") or []
        if not routes or routes[0].get("distanceMeters") is None:
            raise ValueError("Google Maps did not return a driving route for this delivery location.")

        distance_km = (
            Decimal(str(routes[0]["distanceMeters"])) / Decimal("1000")
        ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

        return distance_km


    def build_google_maps_search_url(name, address, city):
        query = urllib.parse.quote_plus(
            ", ".join(
                part for part in [name, address, city]
                if part
            )
        )
        return f"https://www.google.com/maps/search/?api=1&query={query}"


    def coordinate_distance_km(latitude_a, longitude_a, latitude_b, longitude_b):
        """Calculate straight-line distance used only as a safety check for map verification."""
        earth_radius_km = 6371.0088
        lat1 = math.radians(float(latitude_a))
        lat2 = math.radians(float(latitude_b))
        delta_lat = math.radians(float(latitude_b) - float(latitude_a))
        delta_lon = math.radians(float(longitude_b) - float(longitude_a))
        value = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
        )
        return earth_radius_km * 2 * math.asin(math.sqrt(value))


    def google_places_verify_restaurant(restaurant):
        """Find the restaurant in Google Places and return the strongest candidate."""
        api_key = google_maps_api_key()
        if not api_key:
            raise ValueError(
                "Google Maps API key is not configured. Set GOOGLE_MAPS_API_KEY before automatic verification."
            )

        query = ", ".join(
            part for part in [restaurant.name, restaurant.address, restaurant.city]
            if part
        )
        payload = {
            "textQuery": query,
            "languageCode": "en"
        }
        request_object = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchText",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": (
                    "places.id,places.displayName,places.formattedAddress,"
                    "places.location,places.googleMapsUri"
                )
            }
        )

        try:
            with urllib.request.urlopen(request_object, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise ValueError(
                "Google Places could not be reached for restaurant verification."
            ) from exc

        places = result.get("places") or []
        if not places:
            raise ValueError(
                "Google Maps did not find a matching restaurant. Review the address or verify manually."
            )

        candidate = places[0]
        location = candidate.get("location") or {}
        latitude = location.get("latitude")
        longitude = location.get("longitude")
        if latitude is None or longitude is None:
            raise ValueError("Google Maps returned a place without coordinates.")

        return {
            "place_id": candidate.get("id"),
            "name": (candidate.get("displayName") or {}).get("text", restaurant.name),
            "formatted_address": candidate.get("formattedAddress", ""),
            "latitude": Decimal(str(latitude)),
            "longitude": Decimal(str(longitude)),
            "maps_url": candidate.get("googleMapsUri") or build_google_maps_search_url(
                restaurant.name,
                restaurant.address,
                restaurant.city
            )
        }


    def process_expired_donations():
        """Expire donation slots and notify owners exactly once per expiry."""
        now = utc_now()
        expiring = (
            Donation.query
            .filter(
                Donation.status.in_(["AVAILABLE", "CLAIMED"]),
                Donation.collection_end_at.isnot(None),
                Donation.collection_end_at < now
            )
            .all()
        )

        changed = False
        for donation in expiring:
            restaurant = donation.restaurant
            donation.expired_at = now

            if donation.status == "CLAIMED" and donation.organization_id is not None:
                donation.status = "MISSED"
                donation.no_show_at = now
                organization = db.session.get(Organization, donation.organization_id)
                if organization is not None:
                    organization.ngo_penalty_due = money(
                        (organization.ngo_penalty_due or Decimal("0.00")) + Decimal("50.00")
                    )
                    organization.ngo_penalty_order_id = None
                reason = "CLAIMED_DONATION_COLLECTION_WINDOW_EXPIRED"
            else:
                donation.status = "EXPIRED"
                reason = "DONATION_COLLECTION_WINDOW_EXPIRED"

            db.session.add(
                DonationRemovalHistory(
                    donation_id=donation.id,
                    restaurant_id=donation.restaurant_id,
                    removed_by_user_id=None,
                    reason=reason,
                    collection_start_at=donation.collection_start_at,
                    collection_end_at=donation.collection_end_at,
                    removed_at=now
                )
            )

            if restaurant and restaurant.owner_id:
                create_notification(
                    restaurant.owner_id,
                    "Donation collection slot ended",
                    (
                        f'The donation "{donation.description}" at {restaurant.name} '
                        "was not collected during its collection slot. You can re-offer "
                        "it for a new time slot or remove it from the active donation list."
                    ),
                    category="DONATION_EXPIRY"
                )
            changed = True

        if changed:
            db.session.commit()


    def release_stale_checked_in_tables():
        """Safety net: checked-in tables auto-release after the dining window."""
        process_expired_reservations()


    def save_uploaded_image(file_storage, prefix):
        if not file_storage or not getattr(file_storage, "filename", ""):
            return ""
        original = secure_filename(file_storage.filename)
        if not original:
            return ""
        extension = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if extension not in ALLOWED_IMAGE_EXTENSIONS:
            raise ValueError("Only PNG, JPG, JPEG, WEBP and GIF images are allowed.")
        filename = f"{prefix}_{uuid.uuid4().hex}.{extension}"
        file_storage.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
        return url_for("uploaded_file", filename=filename)

    def delete_uploaded_image(url):
        if not url or "/static/uploads/" not in url:
            return
        filename = url.rsplit("/static/uploads/", 1)[-1]
        path = os.path.join(app.config["UPLOAD_FOLDER"], os.path.basename(filename))
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    def reservation_table_conflict(table_id, booking_time, exclude_reservation_id=None):
        query = Reservation.query.filter(
            Reservation.table_id == table_id,
            Reservation.state.in_(["PENDING_PAYMENT", "CONFIRMED", "CHECKED_IN"]),
            Reservation.booking_time <= booking_time + timedelta(minutes=1),
            Reservation.booking_time >= booking_time - timedelta(hours=3)
        )
        if exclude_reservation_id:
            query = query.filter(Reservation.id != exclude_reservation_id)
        return query.first()

    def table_is_available_for_time(table, booking_time, people):
        if not table.active or people > table.capacity:
            return False

        if reservation_table_conflict(
            table.id,
            booking_time
        ):
            return False

        if table.availability_mode == "SECTION":
            if not table.section_start_time or not table.section_end_time:
                return False

            business_timezone = timezone(
                timedelta(
                    hours=5,
                    minutes=30
                )
            )

            selected = booking_time.astimezone(
                business_timezone
            ).strftime("%H:%M")

            if table.section_start_time <= table.section_end_time:
                return (
                    table.section_start_time
                    <= selected
                    <= table.section_end_time
                )

            return (
                selected >= table.section_start_time
                or selected <= table.section_end_time
            )

        return True

    # =================================================
    # MARKETPLACE PAYMENT CALCULATION
    # =================================================

    def calculate_marketplace_amounts(
        restaurant,
        gross_amount
    ):

        gross_amount = money(
            gross_amount
        )

        commission_percent = money(

            restaurant.commission_percent

            if restaurant.commission_percent is not None

            else app.config.get(
                "DEFAULT_COMMISSION_PERCENT",
                Decimal("2.50")
            )

        )


        platform_commission = (

            gross_amount

            * commission_percent

            / Decimal("100")

        ).quantize(

            Decimal("0.01"),

            rounding=ROUND_HALF_UP

        )


        restaurant_net_amount = money(

            gross_amount

            - platform_commission

        )


        return {

            "gross_amount":
                gross_amount,

            "commission_percent":
                commission_percent,

            "platform_commission":
                platform_commission,

            "restaurant_gross_amount":
                gross_amount,

            "restaurant_net_amount":
                restaurant_net_amount

        }


    # =================================================
    # CREATE RESTAURANT SETTLEMENT
    # =================================================

    def create_settlement_for_payment(
        payment
    ):

        existing_settlement = (
            RestaurantSettlement.query
            .filter_by(
                payment_id=payment.id
            )
            .first()
        )


        if existing_settlement:

            return existing_settlement


        reservation = payment.reservation

        restaurant = reservation.restaurant


        settlement = RestaurantSettlement(

            restaurant_id=restaurant.id,

            payment_id=payment.id,

            gross_amount=(
                payment.restaurant_gross_amount
            ),

            platform_commission=(
                payment.platform_commission
            ),

            net_amount=(
                payment.restaurant_net_amount
            ),

            status="PENDING",

            provider=payment.provider,

            scheduled_at=utc_now()

        )


        db.session.add(
            settlement
        )


        return settlement


    # =================================================
    # RAZORPAY HELPERS
    # =================================================

    def razorpay_enabled():

        return (
            str(
                app.config.get(
                    "PAYMENT_PROVIDER",
                    "DEMO"
                )
            ).strip().upper()
            == "RAZORPAY"
        )


    def validate_razorpay_configuration():

        if not razorpay_enabled():
            return

        key_id = str(
            app.config.get(
                "RAZORPAY_KEY_ID",
                ""
            )
            or ""
        ).strip()

        key_secret = str(
            app.config.get(
                "RAZORPAY_KEY_SECRET",
                ""
            )
            or ""
        ).strip()

        if not key_id:
            raise RuntimeError(
                "Razorpay is enabled, but RAZORPAY_KEY_ID is missing "
                "from .env."
            )

        if not key_secret:
            raise RuntimeError(
                "Razorpay is enabled, but RAZORPAY_KEY_SECRET is missing "
                "from .env."
            )

        # Razorpay Key IDs normally identify the environment.
        # This catches the common mistake of mixing Test and Live
        # credentials before the SDK sends the request.
        if not (
            key_id.startswith("rzp_test_")
            or key_id.startswith("rzp_live_")
        ):
            raise RuntimeError(
                "Invalid Razorpay Key ID format. Use the Key ID from "
                "the same Razorpay Test or Live mode as the Key Secret."
            )


    def get_razorpay_client():

        if not razorpay_enabled():
            return None

        validate_razorpay_configuration()

        key_id = str(
            app.config.get(
                "RAZORPAY_KEY_ID",
                ""
            )
        ).strip()

        key_secret = str(
            app.config.get(
                "RAZORPAY_KEY_SECRET",
                ""
            )
        ).strip()

        try:
            import razorpay
        except ImportError as exc:
            raise RuntimeError(
                "The razorpay package is not installed in the active "
                "Python environment. Run: python -m pip install razorpay"
            ) from exc

        try:
            return razorpay.Client(
                auth=(
                    key_id,
                    key_secret
                )
            )
        except Exception as exc:
            raise RuntimeError(
                "Unable to initialize the Razorpay client. "
                "Check that the Razorpay Key ID and Key Secret belong "
                "to the same account and the same mode."
            ) from exc


    def create_razorpay_order(payment):

        client = get_razorpay_client()

        if payment.state == "PAID":
            raise RuntimeError(
                "This payment has already been completed."
            )

        amount_paise = int(
            money(payment.gross_amount)
            * Decimal("100")
        )

        if amount_paise <= 0:
            raise RuntimeError(
                "Payment amount must be greater than zero."
            )

        currency = (
            str(
                payment.currency
                or "INR"
            )
            .strip()
            .upper()
        )

        receipt = str(
            payment.provider_reference
            or generate_payment_reference()
        ).strip()

        order_data = {
            "amount": amount_paise,
            "currency": currency,
            "receipt": receipt,
            "partial_payment": False,
            "notes": {
                "smartserver_payment_id": str(payment.id),
                "reservation_id": str(payment.reservation_id),
            },
        }

        try:
            gateway_order = client.order.create(
                data=order_data
            )
        except Exception as exc:
            message = str(exc).strip()

            # Do not expose the Razorpay secret or authentication
            # header in the browser/debug response.
            lowered = message.lower()

            if (
                "authentication failed" in lowered
                or "invalid key" in lowered
                or "unauthorized" in lowered
                or "401" in lowered
            ):
                raise RuntimeError(
                    "Razorpay authentication failed. Make sure the "
                    "RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are from "
                    "the same Razorpay mode. For tomorrow's demo use "
                    "both credentials from Razorpay Test Mode."
                ) from exc

            if (
                "bad request" in lowered
                or "amount" in lowered
                or "currency" in lowered
            ):
                raise RuntimeError(
                    "Razorpay rejected the order details. "
                    "SmartServer sent a server-calculated amount in INR. "
                    "Check the payment amount and Razorpay Test account."
                ) from exc

            raise RuntimeError(
                "Razorpay order creation failed. "
                "Check the Razorpay Test Mode credentials and account status."
            ) from exc

        gateway_order_id = gateway_order.get("id")

        if not gateway_order_id:
            raise RuntimeError(
                "Razorpay did not return an order ID."
            )

        payment.provider = "RAZORPAY"
        payment.provider_reference = gateway_order_id
        payment.last_gateway_event = "order.created"
        payment.last_gateway_event_at = utc_now()

        db.session.commit()

        return gateway_order_id


    def create_razorpay_commission_order(payout):

        client = get_razorpay_client()

        amount_paise = int(money(payout.amount) * Decimal("100"))

        if amount_paise <= 0:
            raise RuntimeError("Commission payment amount must be greater than zero.")

        order_data = {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": payout.provider_reference,
            "partial_payment": False,
            "notes": {
                "smartserver_commission_payout_id": str(payout.id),
                "restaurant_id": str(payout.restaurant_id),
                "business_date": payout.business_date.isoformat(),
            },
        }

        try:
            gateway_order = client.order.create(data=order_data)
        except Exception as exc:
            raise RuntimeError(
                "Razorpay commission order creation failed. Check the Razorpay Test Mode credentials and account status."
            ) from exc

        gateway_order_id = gateway_order.get("id")
        if not gateway_order_id:
            raise RuntimeError("Razorpay did not return a commission order ID.")

        payout.provider = "RAZORPAY"
        payout.gateway_order_id = gateway_order_id
        payout.status = "PROCESSING"
        db.session.commit()

        return gateway_order_id


    def verify_razorpay_commission_payment(
        payout,
        razorpay_payment_id,
        razorpay_order_id,
        razorpay_signature
    ):

        if not razorpay_payment_id or not razorpay_order_id or not razorpay_signature:
            raise ValueError("Missing Razorpay commission payment verification details.")

        if payout.gateway_order_id != razorpay_order_id:
            raise ValueError("Razorpay commission order does not match this SmartServer payout.")

        secret = str(app.config.get("RAZORPAY_KEY_SECRET", "") or "").strip()
        if not secret:
            raise RuntimeError("Razorpay key secret is not configured.")

        expected_signature = hmac.new(
            secret.encode("utf-8"),
            f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8"),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(expected_signature, razorpay_signature):
            raise ValueError("Razorpay commission payment signature verification failed.")

        client = get_razorpay_client()
        gateway_payment = client.payment.fetch(razorpay_payment_id)
        expected_amount = int(money(payout.amount) * Decimal("100"))

        if gateway_payment.get("order_id") != payout.gateway_order_id:
            raise ValueError("Razorpay commission payment belongs to a different order.")

        if int(gateway_payment.get("amount", 0)) != expected_amount:
            raise ValueError("Razorpay commission payment amount does not match SmartServer.")

        if str(gateway_payment.get("currency", "INR")).upper() != "INR":
            raise ValueError("Razorpay commission payment currency does not match SmartServer.")

        status = str(gateway_payment.get("status", "")).lower()

        if status == "authorized":
            client.payment.capture(
                razorpay_payment_id,
                {"amount": expected_amount, "currency": "INR"}
            )
            gateway_payment = client.payment.fetch(razorpay_payment_id)
            status = str(gateway_payment.get("status", "")).lower()

        if status != "captured":
            raise ValueError(
                f"Razorpay commission payment is not captured. Current status: {status}."
            )

        return gateway_payment


    def create_notification(user_id, title, message, category="GENERAL"):

        notification = Notification(
            user_id=user_id,
            title=title,
            message=message,
            category=category,
            is_read=False
        )

        db.session.add(notification)
        return notification


    def verify_razorpay_payment(
        payment,
        razorpay_payment_id,
        razorpay_order_id,
        razorpay_signature
    ):

        if not razorpay_payment_id:
            raise ValueError("Missing Razorpay payment ID.")

        if not razorpay_order_id:
            raise ValueError("Missing Razorpay order ID.")

        if not razorpay_signature:
            raise ValueError("Missing Razorpay signature.")

        stored_order_id = payment.provider_reference

        if stored_order_id != razorpay_order_id:
            raise ValueError(
                "Razorpay order does not match this SmartServer payment."
            )

        secret = app.config.get(
            "RAZORPAY_KEY_SECRET",
            ""
        )

        if not secret:
            raise RuntimeError(
                "Razorpay key secret is not configured."
            )

        message = (
            f"{stored_order_id}|{razorpay_payment_id}"
        ).encode("utf-8")

        expected_signature = hmac.new(
            secret.encode("utf-8"),
            message,
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            expected_signature,
            razorpay_signature
        ):
            raise ValueError(
                "Razorpay payment signature verification failed."
            )

        client = get_razorpay_client()
        gateway_payment = client.payment.fetch(
            razorpay_payment_id
        )

        gateway_order_id = gateway_payment.get(
            "order_id"
        )
        gateway_amount = int(
            gateway_payment.get("amount", 0)
        )
        expected_amount = int(
            money(payment.gross_amount) * Decimal("100")
        )
        gateway_currency = gateway_payment.get(
            "currency", "INR"
        )
        gateway_status = str(
            gateway_payment.get("status", "")
        ).lower()

        if gateway_order_id != stored_order_id:
            raise ValueError(
                "Razorpay payment belongs to a different order."
            )

        if gateway_amount != expected_amount:
            raise ValueError(
                "Razorpay payment amount does not match the SmartServer order."
            )

        if gateway_currency != (payment.currency or "INR"):
            raise ValueError(
                "Razorpay payment currency does not match the SmartServer order."
            )

        # Razorpay can return AUTHORIZED before the payment is CAPTURED.
        # SmartServer must never mark an authorized payment as PAID.
        # Capture it server-side and verify again before confirming the
        # reservation. Razorpay recommends using capture/status verification
        # on the backend for payment confirmation.
        if gateway_status == "authorized":
            try:
                client.payment.capture(
                    razorpay_payment_id,
                    {
                        "amount": expected_amount,
                        "currency": payment.currency or "INR"
                    }
                )
            except Exception as exc:
                raise ValueError(
                    "Payment was authorized but could not be captured yet. "
                    "Please wait a moment and try again."
                ) from exc

            gateway_payment = client.payment.fetch(
                razorpay_payment_id
            )
            gateway_status = str(
                gateway_payment.get("status", "")
            ).lower()

        if gateway_status != "captured":
            raise ValueError(
                f"Razorpay payment is not captured. Current status: {gateway_status}."
            )

        return gateway_payment


    def finalize_verified_payment(
        payment,
        gateway_payment_id,
        event_name="payment.captured"
    ):

        reservation = payment.reservation

        if payment.state == "PAID" and payment.verified:
            return

        if reservation.state != "PENDING_PAYMENT":
            raise ValueError(
                "This reservation is no longer awaiting payment."
            )

        payment.state = "PAID"
        payment.verified = True
        payment.paid_at = utc_now()
        payment.gateway_payment_id = gateway_payment_id
        payment.last_gateway_event = event_name
        payment.last_gateway_event_at = utc_now()

        reservation.state = "CONFIRMED"

        if reservation.order_type == "TAKEAWAY":
            reservation.fulfillment_status = "AWAITING_PACK"
            create_takeaway_fulfillment(reservation)
            reservation.arrival_deadline = None
        else:
            grace_minutes = max(
                app.config.get(
                    "MIN_ARRIVAL_GRACE_MINUTES",
                    10
                ),
                reservation.restaurant.arrival_grace_minutes
            )

            reservation.arrival_deadline = (
                reservation.booking_time
                + timedelta(minutes=grace_minutes)
            )

        if payment.surcharge_amount and payment.surcharge_amount > Decimal("0.00"):
            current_surcharge = money(
                reservation.customer.food_surcharge_amount or Decimal("0.00")
            )
            reservation.customer.food_surcharge_amount = money(
                max(
                    Decimal("0.00"),
                    current_surcharge - money(payment.surcharge_amount)
                )
            )

        # Settlement is intentionally NOT marked paid here.
        # A real Route transfer must be confirmed separately.
        create_settlement_for_payment(payment)


    def verify_razorpay_webhook_signature(
        raw_body,
        signature
    ):

        secret = app.config.get(
            "RAZORPAY_WEBHOOK_SECRET",
            ""
        )

        if not secret or not signature:
            return False

        expected = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256
        ).hexdigest()

        return hmac.compare_digest(
            expected,
            signature
        )


    # =================================================
    # PUBLIC RESTAURANT SECURITY
    # =================================================

    def get_public_restaurant(
        restaurant_id
    ):

        restaurant = db.session.get(
            Restaurant,
            restaurant_id
        )


        if restaurant is None:

            abort(404)


        if not restaurant.approved:

            abort(404)


        if not restaurant.active:

            abort(404)


        return restaurant


    # =================================================
    # OWNER RESTAURANT SECURITY
    # =================================================

    def get_owner_restaurant(
        restaurant_id
    ):

        return (

            Restaurant.query

            .filter_by(

                id=restaurant_id,

                owner_id=current_user.id

            )

            .first_or_404()

        )


    # =================================================
    # RELEASE CONSEQUENCES
    # =================================================

    def apply_release_consequences(reservation):

        fine_amount = money(
            reservation.restaurant.release_fine_amount or Decimal("0.00")
        )

        reservation.release_fine_amount = fine_amount
        reservation.release_fine_paid = fine_amount <= Decimal("0.00")

        if fine_amount > Decimal("0.00"):
            reservation.release_status = "OWNER_RELEASED_FINE"
        else:
            reservation.release_status = "OWNER_RELEASED"

        customer = reservation.customer

        if customer is not None:
            current_surcharge = money(
                customer.food_surcharge_amount or Decimal("0.00")
            )
            customer.food_surcharge_amount = money(
                current_surcharge + Decimal("10.00")
            )

    # =================================================
    # EXPIRED RESERVATIONS
    # =================================================


    def process_expired_reservations():

        # Donation collection slots use the same lightweight request-driven
        # expiry mechanism as reservations. This does not change the existing
        # reservation expiry rules; it only refreshes donation availability.
        process_expired_donations()

        now = utc_now()

        expired_reservations = (
            Reservation.query
            .filter(
                Reservation.state == "CONFIRMED",
                Reservation.arrival_deadline.isnot(None),
                Reservation.arrival_deadline < now
            )
            .all()
        )

        # A checked-in guest has occupied the table. After the dining
        # window the reservation is completed automatically and the table
        # becomes AVAILABLE again. The owner can also complete it manually.
        auto_complete_after = now - timedelta(minutes=120)
        dining_expired_reservations = (
            Reservation.query
            .filter(
                Reservation.state == "CHECKED_IN",
                Reservation.checked_in_at.isnot(None),
                Reservation.checked_in_at <= auto_complete_after
            )
            .all()
        )

        changed = False

        for reservation in expired_reservations:
            reservation.state = "NO_SHOW"
            reservation.released_at = now
            apply_release_consequences(reservation)
            changed = True

            for order in reservation.orders:
                if order.state not in [
                    "CANCELLED",
                    "SERVED"
                ]:
                    order.state = "PACKED"

                    if order.packed_at is None:
                        order.packed_at = now

            existing_donation = (
                Donation.query
                .filter_by(
                    reservation_id=reservation.id
                )
                .first()
            )

            if existing_donation is None:
                food_names = []
                total_quantity = 0

                for order in reservation.orders:
                    food_names.append(
                        f"{order.quantity} x "
                        f"{order.menu_item.name}"
                    )
                    total_quantity += order.quantity

                if food_names:
                    donation = Donation(
                        restaurant_id=reservation.restaurant_id,
                        reservation_id=reservation.id,
                        description=(
                            "Unclaimed prepaid food: "
                            + ", ".join(food_names)
                        ),
                        quantity_text=(
                            f"{total_quantity} food item(s)"
                        ),
                        status="AVAILABLE"
                    )
                    db.session.add(donation)

        for reservation in dining_expired_reservations:
            # Safety release: if neither the customer nor owner releases the
            # table, SmartServer automatically completes the dining session
            # after the configured safety window. A normal automatic release
            # is not treated as customer misuse, so no release fine or food
            # surcharge is added.
            reservation.state = "COMPLETED"
            reservation.released_at = now
            reservation.release_status = "AUTO_RELEASED"
            reservation.release_fine_amount = money("0.00")
            reservation.release_fine_paid = True
            changed = True

            for order in reservation.orders:
                if order.state in {
                    "PENDING",
                    "CONFIRMED",
                    "PREPARING",
                    "READY",
                    "PACKED"
                }:
                    previous_state = order.state
                    order.state = "SERVED"
                    db.session.add(
                        OrderStatusHistory(
                            order_id=order.id,
                            from_state=previous_state,
                            to_state="SERVED",
                            changed_by_user_id=None,
                            changed_by_role="system",
                            action="AUTO_TABLE_RELEASE",
                            changed_at=now,
                            note="Table automatically released after the dining safety window."
                        )
                    )

            create_notification(
                reservation.customer_id,
                "Table automatically released",
                (
                    f"Your table at {reservation.restaurant.name} was automatically released "
                    "after the SmartServer dining safety window because no manual release was recorded."
                ),
                category="TABLE_RELEASE"
            )

            create_notification(
                reservation.restaurant.owner_id,
                "Table automatically released",
                (
                    f"Table {reservation.table.table_name if reservation.table else reservation.table_id} "
                    f"for reservation {reservation.reservation_code} was automatically released after "
                    "the dining safety window. It is available for the next eligible reservation."
                ),
                category="TABLE_RELEASE"
            )

        if changed:
            db.session.commit()


        # =================================================
        # HOME PAGE
        # =================================================

    @app.route("/static/uploads/<path:filename>")
    def uploaded_file(filename):
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


    @app.route("/")
    def home():

        process_expired_reservations()

        query = request.args.get(
            "query",
            ""
        ).strip()

        city = request.args.get(
            "city",
            ""
        ).strip()

        restaurants_query = Restaurant.query.filter_by(
            approved=True,
            active=True
        )

        if query:

            restaurants_query = restaurants_query.filter(
                or_(
                    Restaurant.name.ilike(
                        f"%{query}%"
                    ),
                    Restaurant.cuisine.ilike(
                        f"%{query}%"
                    ),
                    Restaurant.description.ilike(
                        f"%{query}%"
                    )
                )
            )

        if city:

            restaurants_query = restaurants_query.filter(
                Restaurant.city.ilike(
                    f"%{city}%"
                )
            )

        restaurants = (
            restaurants_query
            .order_by(
                Restaurant.created_at.desc()
            )
            .all()
        )

        # The public home template uses this mapping to display the
        # restaurant availability badge.  The homepage query already
        # limits the marketplace to approved and active restaurants,
        # so each restaurant returned here is currently available from
        # the platform-activation point of view.  Supplying the mapping
        # also keeps the anonymous/logged-out homepage render safe.
        restaurant_open_statuses = {
            restaurant.id: {
                "open": bool(restaurant.active)
            }
            for restaurant in restaurants
        }

        return render_template(
            "home.html",
            restaurants=restaurants,
            query=query,
            city=city,
            restaurant_open_statuses=restaurant_open_statuses
        )


    # =================================================
    # REGISTRATION
    # =================================================

    @app.route(
        "/register",
        methods=[
            "GET",
            "POST"
        ]
    )
    def register():

        if current_user.is_authenticated:

            return redirect(
                url_for(
                    "dashboard"
                )
            )


        if request.method == "POST":

            full_name = request.form.get(
                "full_name",
                ""
            ).strip()


            email = request.form.get(
                "email",
                ""
            ).strip().lower()


            password = request.form.get(
                "password",
                ""
            )


            role = request.form.get(
                "role",
                "customer"
            ).strip().lower()


            allowed_roles = [

                "customer",

                "owner",

                "ngo"

            ]


            if role not in allowed_roles:

                flash(
                    "Invalid account type."
                )

                return redirect(
                    url_for(
                        "register"
                    )
                )


            if (

                not full_name

                or not email

                or not password

            ):

                flash(
                    "Please fill all fields."
                )

                return redirect(
                    url_for(
                        "register"
                    )
                )


            if len(password) < 8:

                flash(
                    "Password must contain at least 8 characters."
                )

                return redirect(
                    url_for(
                        "register"
                    )
                )


            existing_user = (

                User.query

                .filter_by(
                    email=email
                )

                .first()

            )


            if existing_user:

                flash(
                    "Email is already registered."
                )

                return redirect(
                    url_for(
                        "register"
                    )
                )


            # NGO accounts require platform-admin approval before login.
            # Customer and restaurant-owner accounts remain active immediately.
            account_active = role != "ngo"

            user = User(

                full_name=full_name,

                email=email,

                password_hash=(
                    generate_password_hash(
                        password
                    )
                ),

                role=role,

                active=account_active

            )


            try:

                db.session.add(
                    user
                )

                db.session.commit()


            except IntegrityError:

                db.session.rollback()

                flash(
                    "Registration failed."
                )

                return redirect(
                    url_for(
                        "register"
                    )
                )


            if role == "ngo":

                flash(
                    "NGO registration submitted. Your account is pending platform-admin approval. You can login after approval."
                )

            else:

                flash(
                    "Registration successful. Please login."
                )


            return redirect(
                url_for(
                    "login"
                )
            )


        return render_template(
            "register.html"
        )


    # =================================================
    # LOGIN
    # =================================================

    @app.route(
        "/login",
        methods=[
            "GET",
            "POST"
        ]
    )
    def login():

        # Normal login must allow switching from an existing Chef/Owner/etc. session.
        # Otherwise a logged-in Chef is redirected back to the Chef dashboard before
        # the customer credentials are even checked.
        if current_user.is_authenticated:
            logout_user()

        if request.method == "POST":

            email = request.form.get(
                "email",
                ""
            ).strip().lower()


            password = request.form.get(
                "password",
                ""
            )


            user = (

                User.query

                .filter_by(
                    email=email
                )

                .first()

            )


            if user is None:

                flash(
                    "Invalid email or password."
                )

                return redirect(
                    url_for(
                        "login"
                    )
                )


            if not check_password_hash(

                user.password_hash,

                password

            ):

                flash(
                    "Invalid email or password."
                )

                return redirect(
                    url_for(
                        "login"
                    )
                )


            # A restaurant owner cannot login while every approved restaurant
            # owned by that account is inactive. The account itself remains
            # active so the admin can reactivate the restaurant later.
            if user.role == "owner" and owner_restaurant_access_blocked(user):
                restaurant = (
                    Restaurant.query
                    .filter_by(
                        owner_id=user.id,
                        approved=True,
                        active=False
                    )
                    .order_by(Restaurant.created_at.desc())
                    .first()
                )
                flash(
                    restaurant_closed_message(restaurant.name)
                    if restaurant
                    else "Your restaurant is currently closed on SmartServer. Please contact the admin."
                )
                return redirect(url_for("login"))

            # Chef accounts are intentionally allowed to authenticate while
            # pending. Their permissions remain locked until the restaurant
            # owner approves the ChefAssignment.
            if user.role == "chef" and chef_restaurant_access_blocked(user):
                assignment = (
                    ChefAssignment.query
                    .filter_by(
                        user_id=user.id,
                        status="APPROVED"
                    )
                    .join(
                        Restaurant,
                        ChefAssignment.restaurant_id == Restaurant.id
                    )
                    .filter(Restaurant.active.is_(False))
                    .order_by(ChefAssignment.approved_at.desc())
                    .first()
                )
                flash(
                    restaurant_closed_message(assignment.restaurant.name)
                    if assignment and assignment.restaurant
                    else "Your restaurant is currently closed on SmartServer. Please contact the admin."
                )
                return redirect(url_for("login"))

            if user.role == "ngo" and organization_access_blocked(user):
                organization = (
                    Organization.query
                    .filter_by(
                        user_id=user.id,
                        approved=True,
                        active=False
                    )
                    .first()
                )
                flash(
                    organization_closed_message(organization.name)
                    if organization
                    else "Your organization is currently inactive on SmartServer. Please contact the admin."
                )
                return redirect(url_for("login"))

            if user.role != "chef" and not user.active:
                if user.role == "ngo":
                    flash("Your NGO account is waiting for platform-admin approval. Please try again after approval.")
                else:
                    flash("Your account is currently inactive.")
                return redirect(url_for("login"))

            login_user(
                user,
                remember=True
            )

            if user.role == "delivery_partner":
                assignment = (
                    DeliveryPartnerAssignment.query
                    .filter_by(user_id=user.id)
                    .order_by(DeliveryPartnerAssignment.created_at.desc())
                    .first()
                )
                if assignment is not None and assignment.status == "APPROVED" and user.active:
                    return redirect(url_for("delivery_partner_dashboard"))
                return redirect(url_for("delivery_partner_pending"))

            if user.role == "chef":
                assignment = (
                    ChefAssignment.query
                    .filter_by(user_id=user.id)
                    .order_by(ChefAssignment.created_at.desc())
                    .first()
                )
                if assignment is not None and assignment.status == "APPROVED" and user.active:
                    return redirect(url_for("chef_dashboard"))
                return redirect(url_for("chef_pending"))

            return redirect(url_for("dashboard"))


        return render_template(
            "login.html"
        )


    # =================================================
    # CHEF SELF-REGISTRATION / ACCESS
    # =================================================

    @app.route("/chef/register", methods=["GET", "POST"])
    def chef_register():

        if current_user.is_authenticated:
            if current_user.role == "chef":
                return redirect(url_for("chef_pending"))
            return redirect(url_for("dashboard"))

        restaurants = (
            Restaurant.query
            .filter_by(approved=True, active=True)
            .order_by(Restaurant.name.asc())
            .all()
        )

        if request.method == "POST":
            full_name = (
                request.form.get("full_name")
                or request.form.get("name")
                or ""
            ).strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            experience_years_text = (
                request.form.get(
                    "experience_years",
                    ""
                )
                or ""
            ).strip()

            qualification = (
                request.form.get(
                    "qualification",
                    ""
                )
                or ""
            ).strip()

            contact_number = (
                request.form.get(
                    "contact_number",
                    ""
                )
                or ""
            ).strip()

            restaurant_id = request.form.get("restaurant_id", "").strip()

            form_data = {
                "full_name": full_name,
                "email": email,
                "restaurant_id": restaurant_id,
            }

            if not full_name:
                flash("Please enter your full name.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            if len(full_name) < 2:
                flash("Please enter a valid full name.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            if not email:
                flash("Please enter your email address.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            if not password:
                flash("Please enter a password.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            if not experience_years_text or not qualification or not contact_number:
                flash("Experience, qualification and contact number are compulsory.", "error")
                return render_template("chef_register.html", restaurants=restaurants, form_data=form_data)

            try:
                experience_years = Decimal(experience_years_text)
                if experience_years < 0 or experience_years > 60:
                    raise ValueError
            except (InvalidOperation, ValueError):
                flash("Please enter valid chef experience years.", "error")
                return render_template("chef_register.html", restaurants=restaurants, form_data=form_data)

            if len(contact_number) < 7:
                flash("Please enter a valid chef contact number.", "error")
                return render_template("chef_register.html", restaurants=restaurants, form_data=form_data)

            if len(password) < 8:
                flash("Chef password must contain at least 8 characters.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            if not restaurant_id:
                flash("Please select a restaurant.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            try:
                restaurant_id = int(restaurant_id)
            except (TypeError, ValueError):
                flash("Please select a valid restaurant.", "error")
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            restaurant = (
                Restaurant.query
                .filter_by(
                    id=restaurant_id,
                    approved=True,
                    active=True
                )
                .first()
            )

            if restaurant is None:
                flash(
                    "The selected restaurant is unavailable. Please choose another restaurant.",
                    "error"
                )
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            existing_user = User.query.filter_by(email=email).first()

            if existing_user is not None:
                if existing_user.role != "chef":
                    flash(
                        "This email is already registered with another SmartServer account.",
                        "error"
                    )
                    return render_template(
                        "chef_register.html",
                        restaurants=restaurants,
                        form_data=form_data
                    )

                assignment = (
                    ChefAssignment.query
                    .filter_by(
                        restaurant_id=restaurant.id,
                        user_id=existing_user.id
                    )
                    .first()
                )

                if assignment is not None:
                    if assignment.status == "APPROVED":
                        flash(
                            f"Your chef account is already approved for {restaurant.name}. Please login.",
                            "success"
                        )
                        return redirect(url_for("chef_login"))

                    if assignment.status == "SUSPENDED":
                        flash(
                            f"Your chef account is currently suspended for {restaurant.name}.",
                            "error"
                        )
                        return redirect(url_for("chef_login"))

                    if assignment.status == "REJECTED":
                        assignment.status = "PENDING"
                        assignment.created_at = utc_now()
                        assignment.approved_at = None
                        assignment.experience_years = experience_years
                        assignment.qualification = qualification
                        assignment.contact_number = contact_number
                        existing_user.full_name = full_name
                        existing_user.password_hash = generate_password_hash(password)
                        existing_user.active = False
                        db.session.commit()

                        flash(
                            f"Your chef application for {restaurant.name} has been submitted again and is waiting for owner approval.",
                            "success"
                        )
                        return redirect(
                            url_for(
                                "chef_pending_public",
                                assignment_id=assignment.id
                            )
                        )

                    flash(
                        f"Your chef application for {restaurant.name} is already waiting for owner approval.",
                        "success"
                    )
                    return redirect(
                        url_for(
                            "chef_pending_public",
                            assignment_id=assignment.id
                        )
                    )

                existing_user.full_name = full_name
                existing_user.password_hash = generate_password_hash(password)
                existing_user.active = False
                user = existing_user

            else:
                user = User(
                    full_name=full_name,
                    email=email,
                    password_hash=generate_password_hash(password),
                    role="chef",
                    active=False
                )
                db.session.add(user)
                db.session.flush()

            assignment = ChefAssignment(
                restaurant_id=restaurant.id,
                user_id=user.id,
                status="PENDING",
                experience_years=experience_years,
                qualification=qualification,
                contact_number=contact_number
            )
            db.session.add(assignment)

            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                flash(
                    "This chef account could not be created because the email or application already exists. Please login or try another email.",
                    "error"
                )
                return render_template(
                    "chef_register.html",
                    restaurants=restaurants,
                    form_data=form_data
                )

            flash(
                f"Chef account created successfully. Your application for {restaurant.name} is waiting for owner approval.",
                "success"
            )

            return redirect(
                url_for(
                    "chef_pending_public",
                    assignment_id=assignment.id
                )
            )

        return render_template(
            "chef_register.html",
            restaurants=restaurants,
            form_data={
                "full_name": "",
                "email": "",
                "restaurant_id": "",
                "experience_years": "",
                "qualification": "",
                "contact_number": ""
            }
        )


    @app.route("/chef")
    def chef_entry():
        return redirect(url_for("chef_login"))


    @app.route("/chef/login", methods=["GET", "POST"])
    def chef_login():

        if current_user.is_authenticated:
            if current_user.role == "chef":
                assignment = (
                    ChefAssignment.query
                    .filter_by(user_id=current_user.id)
                    .order_by(ChefAssignment.created_at.desc())
                    .first()
                )

                if (
                    assignment is not None
                    and assignment.status == "APPROVED"
                    and current_user.active
                ):
                    return redirect(url_for("chef_dashboard"))

                return redirect(url_for("chef_pending"))

            logout_user()

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            user = User.query.filter_by(email=email, role="chef").first()

            if user is None or not check_password_hash(user.password_hash, password):
                flash("Invalid chef email or password.")
                return redirect(url_for("chef_login"))

            if chef_restaurant_access_blocked(user):
                assignment = (
                    ChefAssignment.query
                    .filter_by(
                        user_id=user.id,
                        status="APPROVED"
                    )
                    .join(
                        Restaurant,
                        ChefAssignment.restaurant_id == Restaurant.id
                    )
                    .filter(Restaurant.active.is_(False))
                    .order_by(ChefAssignment.approved_at.desc())
                    .first()
                )
                flash(
                    restaurant_closed_message(assignment.restaurant.name)
                    if assignment and assignment.restaurant
                    else "Your restaurant is currently closed on SmartServer. Please contact the admin."
                )
                return redirect(url_for("chef_login"))

            login_user(user, remember=True)

            assignment = (
                ChefAssignment.query
                .filter_by(user_id=user.id)
                .order_by(ChefAssignment.created_at.desc())
                .first()
            )

            if assignment and assignment.status == "APPROVED" and user.active:
                return redirect(url_for("chef_dashboard"))

            return redirect(url_for("chef_pending"))

        return render_template("chef_login.html")


    @app.route("/chef/pending")
    @login_required
    def chef_pending():
        if current_user.role != "chef":
            abort(403)

        assignment = (
            ChefAssignment.query
            .filter_by(user_id=current_user.id)
            .order_by(ChefAssignment.created_at.desc())
            .first()
        )

        if assignment is None:
            logout_user()
            flash("No chef application was found for this account.")
            return redirect(url_for("chef_register"))

        if assignment.status == "APPROVED" and current_user.active:
            return redirect(url_for("chef_dashboard"))

        return render_template(
            "chef_pending.html",
            chef=current_user,
            assignment=assignment,
            restaurant=assignment.restaurant
        )


    @app.route("/chef/pending/<int:assignment_id>")
    def chef_pending_public(assignment_id):
        assignment = ChefAssignment.query.get_or_404(assignment_id)
        if assignment.status == "APPROVED" and assignment.user.active:
            return redirect(url_for("chef_login"))
        return render_template(
            "chef_pending.html",
            chef=assignment.user,
            assignment=assignment,
            restaurant=assignment.restaurant,
            public_view=True
        )


    # =================================================
    # DELIVERY PARTNER SELF-REGISTRATION / ACCESS
    # =================================================

    @app.route("/delivery-partner/register", methods=["GET", "POST"])
    def delivery_partner_register():

        if current_user.is_authenticated:
            if current_user.role == "delivery_partner":
                return redirect(url_for("delivery_partner_pending"))
            return redirect(url_for("dashboard"))

        restaurants = (
            Restaurant.query
            .filter_by(approved=True, active=True)
            .order_by(Restaurant.name.asc())
            .all()
        )

        if request.method == "POST":
            full_name = (request.form.get("full_name") or "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            contact_number = (request.form.get("contact_number") or "").strip()
            vehicle_type = (request.form.get("vehicle_type") or "").strip()
            restaurant_id = request.form.get("restaurant_id", type=int)

            restaurant = Restaurant.query.filter_by(id=restaurant_id, approved=True, active=True).first() if restaurant_id else None

            if not full_name or len(full_name) < 2:
                flash("Please enter your full name.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)
            if not email or "@" not in email:
                flash("Please enter a valid email address.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)
            if len(password) < 8:
                flash("Password must contain at least 8 characters.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)
            if not contact_number:
                flash("Please enter your contact number.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)
            if restaurant is None:
                flash("Select an approved restaurant that you want to deliver for.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)

            existing_user = User.query.filter_by(email=email).first()
            if existing_user is not None:
                flash("An account with this email already exists. Please use the existing account or another email.", "error")
                return render_template("delivery_partner_register.html", restaurants=restaurants)

            user = User(
                full_name=full_name,
                email=email,
                password_hash=generate_password_hash(password),
                role="delivery_partner",
                active=True
            )
            db.session.add(user)
            db.session.flush()

            assignment = DeliveryPartnerAssignment(
                restaurant_id=restaurant.id,
                user_id=user.id,
                status="PENDING",
                contact_number=contact_number,
                vehicle_type=vehicle_type
            )
            db.session.add(assignment)
            db.session.commit()

            flash(f"Delivery partner profile created for {restaurant.name}. Wait for restaurant-owner approval before taking delivery orders.")
            return redirect(url_for("delivery_partner_login"))

        return render_template("delivery_partner_register.html", restaurants=restaurants)


    @app.route("/delivery-partner/login", methods=["GET", "POST"])
    def delivery_partner_login():

        if current_user.is_authenticated:
            if current_user.role == "delivery_partner":
                return redirect(url_for("delivery_partner_dashboard"))
            logout_user()

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email, role="delivery_partner").first()

            if user is None or not check_password_hash(user.password_hash, password):
                flash("Invalid delivery partner email or password.", "error")
                return redirect(url_for("delivery_partner_login"))

            if not user.active:
                flash("Your delivery partner account is inactive. Please contact the restaurant owner or platform admin.", "error")
                return redirect(url_for("delivery_partner_login"))

            login_user(user, remember=True)
            assignment = (
                DeliveryPartnerAssignment.query
                .filter_by(user_id=user.id)
                .order_by(DeliveryPartnerAssignment.created_at.desc())
                .first()
            )
            if assignment is not None and assignment.status == "APPROVED":
                return redirect(url_for("delivery_partner_dashboard"))
            return redirect(url_for("delivery_partner_pending"))

        return render_template("delivery_partner_login.html")


    @app.route("/delivery-partner/pending")
    @login_required
    def delivery_partner_pending():
        if current_user.role != "delivery_partner":
            abort(403)
        assignment = (
            DeliveryPartnerAssignment.query
            .filter_by(user_id=current_user.id)
            .order_by(DeliveryPartnerAssignment.created_at.desc())
            .first()
        )
        if assignment is None:
            logout_user()
            flash("No delivery partner application was found.", "error")
            return redirect(url_for("delivery_partner_register"))
        if assignment.status == "APPROVED" and current_user.active:
            return redirect(url_for("delivery_partner_dashboard"))
        return render_template("delivery_partner_pending.html", partner=current_user, assignment=assignment, restaurant=assignment.restaurant)


    # =================================================
    # LOGOUT
    # =================================================

    @app.route("/logout")
    @login_required
    def logout():

        logout_user()

        flash(
            "You have been logged out."
        )

        return redirect(
            url_for(
                "home"
            )
        )


    # =================================================
    # DASHBOARD ROUTER
    # =================================================

    @app.route("/dashboard")
    @login_required
    def dashboard():

        if current_user.role == "customer":

            return redirect(
                url_for(
                    "customer_dashboard"
                )
            )


        if current_user.role == "owner":

            process_expired_reservations()
            return redirect(
                url_for(
                    "owner_dashboard"
                )
            )


        if current_user.role == "ngo":

            return redirect(
                url_for(
                    "ngo_dashboard"
                )
            )


        if current_user.role == "admin":

            process_expired_reservations()
            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )


        if current_user.role == "chef":

            assignment = (
                ChefAssignment.query
                .filter_by(user_id=current_user.id)
                .order_by(ChefAssignment.created_at.desc())
                .first()
            )

            if assignment is not None and assignment.status == "APPROVED" and current_user.active:
                return redirect(url_for("chef_dashboard"))

            return redirect(url_for("chef_pending"))


        abort(403)


    # =================================================
    # CUSTOMER DASHBOARD
    # =================================================

    @app.route(
        "/customer/dashboard"
    )
    @roles_required(
        "customer"
    )
    def customer_dashboard():

        process_expired_reservations()

        reservations = (
            Reservation.query
            .filter_by(customer_id=current_user.id)
            .order_by(Reservation.created_at.desc())
            .all()
        )
        orders = []
        for reservation in reservations:
            orders.extend(reservation.orders)
        orders.sort(key=lambda order: order.created_at or order.reservation.created_at, reverse=True)
        active_bookings = sum(1 for reservation in reservations if reservation.state in {"CONFIRMED", "CHECKED_IN"})
        paid_orders = sum(1 for order in orders if order.reservation.payment and order.reservation.payment.state == "PAID" and order.reservation.payment.verified)
        order_fulfillment_notifications = (
            Notification.query
            .filter_by(user_id=current_user.id, category="ORDER_FULFILLMENT")
            .order_by(Notification.created_at.desc())
            .limit(10)
            .all()
        )
        return render_template(
            "customer_dashboard.html",
            bookings=reservations,
            reservations=reservations,
            orders=orders,
            active_bookings=active_bookings,
            paid_orders=paid_orders,
            order_fulfillment_notifications=order_fulfillment_notifications,
            current_time=utc_now(),
            food_surcharge_amount=money(
                current_user.food_surcharge_amount or Decimal("0.00")
            )
        )


    # =================================================
    # PUBLIC RESTAURANT PAGE
    # =================================================

    @app.route(
        "/restaurant/<int:restaurant_id>"
    )
    def restaurant_page(
        restaurant_id
    ):

        restaurant = (
            get_public_restaurant(
                restaurant_id
            )
        )


        menu_items = (

            MenuItem.query

            .filter_by(

                restaurant_id=restaurant.id,

                available=True

            )

            .order_by(

                MenuItem.compartment,

                MenuItem.category,

                MenuItem.name

            )

            .all()

        )


        tables = (
            RestaurantTable.query
            .filter_by(restaurant_id=restaurant.id, active=True)
            .order_by(RestaurantTable.capacity)
            .all()
        )

        reservation_form = session.pop("reservation_form", {})
        reservation_error_field = session.pop("reservation_error_field", "")

        return render_template(
            "restaurant.html",
            restaurant=restaurant,
            menu_items=menu_items,
            tables=tables,
            restaurant_photos=restaurant.photos,
            reservation_form=reservation_form,
            reservation_error_field=reservation_error_field
        )


    # =================================================
    # CREATE RESERVATION
    # =================================================

    @app.route(
        "/restaurant/<int:restaurant_id>/reserve",
        methods=["POST"]
    )
    @roles_required(
        "customer"
    )
    def create_reservation(
        restaurant_id
    ):

        restaurant = (
            get_public_restaurant(
                restaurant_id
            )
        )

        # Release stale checked-in tables before calculating current availability.
        process_expired_reservations()


        order_type = request.form.get(
            "order_type",
            "DINE_IN"
        ).strip().upper()

        if order_type not in {"DINE_IN", "TAKEAWAY"}:
            order_type = "DINE_IN"

        # Restaurant-delivery requires admin location verification. Until the
        # restaurant is verified, keep online packed ordering locked while the
        # existing at-restaurant/dine-in flow remains available.
        if order_type == "TAKEAWAY" and restaurant.map_verification_status != "VERIFIED":
            flash(
                "Online packed orders are locked because admin verification of this restaurant is not complete. "
                "You can still use the at-restaurant/offline ordering flow."
            )
            return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

        takeaway_method = request.form.get(
            "takeaway_method",
            ""
        ).strip().upper()

        if order_type == "TAKEAWAY" and takeaway_method not in {
            "SELF_PICKUP",
            "RESTAURANT_DELIVERY"
        }:
            takeaway_method = "SELF_PICKUP"

        table_id = request.form.get(
            "table_id",
            type=int
        )

        people = request.form.get(
            "people",
            type=int
        )

        booking_date_text = request.form.get(
            "booking_date",
            ""
        ).strip()

        booking_time_text = request.form.get(
            "booking_time",
            ""
        ).strip()

        customer_location_text = request.form.get(
            "customer_location",
            ""
        ).strip()

        session["reservation_form"] = {
            "booking_date": booking_date_text,
            "booking_time": booking_time_text,
            "people": request.form.get("people", "").strip(),
            "table_id": request.form.get("table_id", "").strip(),
            "order_type": order_type,
            "takeaway_method": takeaway_method,
            "customer_location": customer_location_text,
        }

        # -------------------------------------------------
        # DINE-IN: KEEP THE EXISTING TABLE RESERVATION FLOW
        # -------------------------------------------------
        if order_type == "DINE_IN":
            if not table_id or not people or not booking_date_text or not booking_time_text:
                missing_field = (
                    "booking_date" if not booking_date_text else
                    "booking_time" if not booking_time_text else
                    "people" if not people else
                    "table_id"
                )
                session["reservation_error_field"] = missing_field
                flash(
                    "Please fill the missing reservation detail: "
                    + missing_field.replace("_", " ")
                    + "."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            if people <= 0:
                session["reservation_error_field"] = "people"
                flash("Number of people must be greater than zero.")
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            table = (
                RestaurantTable.query
                .filter_by(
                    id=table_id,
                    restaurant_id=restaurant.id,
                    active=True
                )
                .first()
            )

            if table is None:
                session["reservation_error_field"] = "table_id"
                flash("Invalid table selected.")
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            if people > table.capacity:
                session["reservation_error_field"] = "people"
                flash(
                    "Selected table does not have enough capacity. "
                    "Reduce the guest count or select another table."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))
        else:
            # Food-only orders do not consume a real restaurant table.
            table = get_or_create_takeaway_table(restaurant)
            table_id = table.id
            people = 1

        # -------------------------------------------------
        # BOOKING TIME
        # -------------------------------------------------
        if order_type == "TAKEAWAY":
            booking_time = utc_now()
        else:
            try:
                business_timezone = timezone(
                    timedelta(hours=5, minutes=30)
                )

                booking_date = datetime.strptime(
                    booking_date_text,
                    "%Y-%m-%d"
                ).date()

                booking_clock = datetime.strptime(
                    booking_time_text,
                    "%H:%M"
                ).time()

                booking_time_local = datetime.combine(
                    booking_date,
                    booking_clock
                ).replace(
                    tzinfo=business_timezone
                )

                booking_time = booking_time_local.astimezone(
                    timezone.utc
                )

            except ValueError:
                try:
                    booking_time = datetime.fromisoformat(
                        booking_time_text
                    )
                except ValueError:
                    session["reservation_error_field"] = "booking_time"
                    flash(
                        "Invalid booking date and time. Please select a valid date and time."
                    )
                    return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

                if booking_time.tzinfo is None:
                    business_timezone = timezone(
                        timedelta(hours=5, minutes=30)
                    )
                    booking_time = booking_time.replace(
                        tzinfo=business_timezone
                    )

                booking_time = booking_time.astimezone(timezone.utc)

            if booking_time <= utc_now():
                session["reservation_error_field"] = "booking_time"
                flash("Booking time must be in the future.")
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            if not table_is_available_for_time(table, booking_time, people):
                session["reservation_error_field"] = "table_id"
                flash(
                    "This table is not available for the selected time slot. "
                    "Please choose another table."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            conflict = reservation_table_conflict(table.id, booking_time)
            if conflict:
                session["reservation_error_field"] = "table_id"
                flash(
                    "This table is already reserved for the selected time. "
                    "Please choose another table."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

        # -------------------------------------------------
        # RESTAURANT DELIVERY DISTANCE
        # -------------------------------------------------
        customer_latitude = None
        customer_longitude = None
        route_distance_km = Decimal("0.000")
        delivery_charge_amount = Decimal("0.00")

        if order_type == "TAKEAWAY" and takeaway_method == "RESTAURANT_DELIVERY":
            if restaurant.map_verification_status != "VERIFIED":
                flash(
                    "Restaurant delivery is not available until the restaurant's Google Maps location is verified by SmartServer admin."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            if restaurant.latitude is None or restaurant.longitude is None:
                flash(
                    "Restaurant delivery is not available because the restaurant has no verified map coordinates."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            if not customer_location_text:
                session["reservation_error_field"] = "customer_location"
                flash(
                    "Enter the delivery location you want SmartServer to use for the current order."
                )
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

            try:
                customer_location = geocode_google_location(customer_location_text)
                customer_latitude = customer_location["latitude"]
                customer_longitude = customer_location["longitude"]
                route_distance_km = google_routes_distance_km(
                    customer_latitude,
                    customer_longitude,
                    restaurant.latitude,
                    restaurant.longitude
                )
                delivery_charge_amount = money(
                    route_distance_km
                    * money(restaurant.delivery_charge_per_km or Decimal("0.00"))
                )
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("restaurant_page", restaurant_id=restaurant.id))

        try:

            reservation = Reservation(

                reservation_code=(
                    generate_reservation_code()
                ),

                customer_id=current_user.id,

                restaurant_id=restaurant.id,

                table_id=table.id,

                booking_time=booking_time,

                people=people,

                state="PENDING_PAYMENT",

                order_type=order_type,

                takeaway_method=(
                    takeaway_method
                    if order_type == "TAKEAWAY"
                    else None
                ),

                customer_location_text=(
                    customer_location_text
                    if order_type == "TAKEAWAY"
                    and takeaway_method == "RESTAURANT_DELIVERY"
                    else None
                ),

                customer_latitude=customer_latitude,

                customer_longitude=customer_longitude,

                route_distance_km=route_distance_km,

                delivery_charge_amount=delivery_charge_amount,

                fulfillment_status=(
                    "AWAITING_PAYMENT"
                    if order_type == "TAKEAWAY"
                    else "NOT_APPLICABLE"
                )

            )


            db.session.add(
                reservation
            )

            db.session.flush()


            selected_items = request.form.getlist(
                "menu_item_id"
            )


            quantities = request.form.getlist(
                "quantity"
            )


            total = Decimal(
                "0.00"
            )


            for index, item_id in enumerate(
                selected_items
            ):

                try:

                    menu_item_id = int(
                        item_id
                    )

                    quantity = int(
                        quantities[index]
                    )

                except (
                    ValueError,
                    IndexError
                ):

                    continue


                if quantity <= 0:

                    continue


                menu_item = (

                    MenuItem.query

                    .filter_by(

                        id=menu_item_id,

                        restaurant_id=restaurant.id,

                        available=True

                    )

                    .first()

                )


                if menu_item is None:

                    continue


                unit_price = money(
                    menu_item.price
                )


                order = Order(

                    reservation_id=reservation.id,

                    menu_item_id=menu_item.id,

                    quantity=quantity,

                    unit_price=unit_price,

                    state="PENDING"

                )


                db.session.add(
                    order
                )


                total += (

                    unit_price

                    * quantity

                )


            total = money(
                total
            )


            if total <= Decimal("0.00"):

                db.session.rollback()

                flash(
                    "Please select at least one food item."
                )

                return redirect(
                    url_for(
                        "restaurant_page",
                        restaurant_id=restaurant.id
                    )
                )


            # =========================================
            # CUSTOMER RELEASE SURCHARGE
            # =========================================

            customer_surcharge = money(
                current_user.food_surcharge_amount or Decimal("0.00")
            )

            commission_base_total = money(total)

            if customer_surcharge > Decimal("0.00"):
                commission_base_total = money(
                    commission_base_total + customer_surcharge
                )

            total = money(
                commission_base_total + delivery_charge_amount
            )

            reservation.delivery_charge_amount = delivery_charge_amount

            # =========================================
            # MARKETPLACE PAYMENT CALCULATION
            # =========================================
            # Delivery distance is a restaurant delivery charge. The existing
            # SmartServer commission is calculated from the food/surcharge base
            # so the delivery charge itself is not silently treated as platform
            # commission.

            amounts = (
                calculate_marketplace_amounts(
                    restaurant,
                    commission_base_total
                )
            )

            amounts["gross_amount"] = total
            amounts["restaurant_gross_amount"] = total
            amounts["restaurant_net_amount"] = money(
                total - amounts["platform_commission"]
            )


            payment = Payment(

                reservation_id=reservation.id,

                gross_amount=(
                    amounts["gross_amount"]
                ),

                amount=(
                    amounts["gross_amount"]
                ),

                surcharge_amount=customer_surcharge,

                commission_percent=(
                    amounts["commission_percent"]
                ),

                platform_commission=(
                    amounts["platform_commission"]
                ),

                restaurant_gross_amount=(
                    amounts[
                        "restaurant_gross_amount"
                    ]
                ),

                restaurant_net_amount=(
                    amounts[
                        "restaurant_net_amount"
                    ]
                ),

                currency="INR",

                provider=app.config.get(
                    "PAYMENT_PROVIDER",
                    "DEMO"
                ),

                provider_reference=(
                    generate_payment_reference()
                ),

                state="PENDING",

                verified=False

            )


            db.session.add(
                payment
            )


            db.session.commit()


        except Exception:

            db.session.rollback()

            flash(
                "Unable to create reservation. Please try again."
            )

            return redirect(
                url_for(
                    "restaurant_page",
                    restaurant_id=restaurant.id
                )
            )


        return redirect(

            url_for(

                "payment_page",

                reservation_id=reservation.id

            )

        )


    # =================================================
    # PAYMENT PAGE
    # =================================================

    @app.route(
        "/payment/<int:reservation_id>"
    )
    @roles_required(
        "customer"
    )
    def payment_page(
        reservation_id
    ):

        reservation = (
            Reservation.query
            .filter_by(
                id=reservation_id,
                customer_id=current_user.id
            )
            .first_or_404()
        )

        payment = reservation.payment

        if payment is None:
            abort(404)

        razorpay_order_id = None
        razorpay_error = None

        if (
            razorpay_enabled()
            and payment.state != "PAID"
        ):
            try:
                validate_razorpay_configuration()
                if not payment.provider_reference.startswith("order_"):
                    razorpay_order_id = create_razorpay_order(
                        payment
                    )
                else:
                    razorpay_order_id = payment.provider_reference
            except Exception as exc:
                db.session.rollback()
                razorpay_error = str(exc)

        return render_template(
            "payment.html",
            reservation=reservation,
            payment=payment,
            payment_provider=str(
                app.config.get("PAYMENT_PROVIDER", "DEMO")
            ).upper(),
            razorpay_key_id=app.config.get(
                "RAZORPAY_KEY_ID",
                ""
            ),
            razorpay_order_id=razorpay_order_id,
            razorpay_theme_color=app.config.get(
                "RAZORPAY_THEME_COLOR",
                "#00e5ff"
            ),
            razorpay_error=razorpay_error
        )


    # =================================================
    # RAZORPAY PAYMENT VERIFICATION
    # =================================================

    @app.route(
        "/payment/<int:reservation_id>/razorpay/verify",
        methods=["POST"]
    )
    @roles_required(
        "customer"
    )
    def verify_razorpay_payment_route(
        reservation_id
    ):

        reservation = (
            Reservation.query
            .filter_by(
                id=reservation_id,
                customer_id=current_user.id
            )
            .first_or_404()
        )

        payment = reservation.payment

        if payment is None:
            abort(404)

        if not razorpay_enabled():
            abort(404)

        data = request.get_json(silent=True) or {}

        razorpay_payment_id = str(
            data.get("razorpay_payment_id", "")
        ).strip()
        razorpay_order_id = str(
            data.get("razorpay_order_id", "")
        ).strip()
        razorpay_signature = str(
            data.get("razorpay_signature", "")
        ).strip()

        try:
            gateway_payment = verify_razorpay_payment(
                payment,
                razorpay_payment_id,
                razorpay_order_id,
                razorpay_signature
            )

            finalize_verified_payment(
                payment,
                gateway_payment.get("id"),
                "payment.captured"
            )

            db.session.commit()

            return {
                "ok": True,
                "redirect_url": url_for(
                    "customer_dashboard"
                )
            }

        except Exception as exc:
            db.session.rollback()

            return {
                "ok": False,
                "message": str(exc)
            }, 400


    # =================================================
    # RAZORPAY WEBHOOK
    # =================================================

    @app.route(
        "/webhooks/razorpay",
        methods=["POST"]
    )
    def razorpay_webhook():

        if not razorpay_enabled():
            return "", 404

        raw_body = request.get_data()
        signature = request.headers.get(
            "X-Razorpay-Signature",
            ""
        )

        if not verify_razorpay_webhook_signature(
            raw_body,
            signature
        ):
            return "Invalid webhook signature", 400

        try:
            payload = json.loads(
                raw_body.decode("utf-8")
            )
        except (
            UnicodeDecodeError,
            json.JSONDecodeError
        ):
            return "Invalid webhook payload", 400

        event_id = request.headers.get(
            "X-Razorpay-Event-Id",
            ""
        ).strip()

        event_type = str(
            payload.get("event", "")
        )

        if not event_id:
            event_id = (
                "body-"
                + hashlib.sha256(raw_body).hexdigest()
            )

        existing_event = (
            PaymentWebhookEvent.query
            .filter_by(
                provider="RAZORPAY",
                event_id=event_id
            )
            .first()
        )

        if existing_event:
            return "OK", 200

        event_record = PaymentWebhookEvent(
            provider="RAZORPAY",
            event_id=event_id,
            event_type=event_type,
            payload_json=json.dumps(
                payload,
                separators=(",", ":")
            ),
            processed=False,
            created_at=utc_now()
        )

        db.session.add(event_record)
        db.session.flush()

        try:
            if event_type in (
                "payment.captured",
                "payment.authorized"
            ):
                entity = (
                    payload
                    .get("payload", {})
                    .get("payment", {})
                    .get("entity", {})
                )

                gateway_payment_id = entity.get("id")
                gateway_order_id = entity.get("order_id")

                if gateway_payment_id and gateway_order_id:
                    payment = (
                        Payment.query
                        .filter_by(
                            provider="RAZORPAY",
                            provider_reference=gateway_order_id
                        )
                        .first()
                    )

                    if payment:
                        if event_type == "payment.captured":
                            finalize_verified_payment(
                                payment,
                                gateway_payment_id,
                                event_type
                            )
                        else:
                            payment.last_gateway_event = event_type
                            payment.last_gateway_event_at = utc_now()

            event_record.processed = True
            db.session.commit()

        except Exception:
            db.session.rollback()
            return "Webhook processing failed", 500

        return "OK", 200


    # =================================================
    # PAYMENT DIAGNOSTICS
    # =================================================

    @app.route(
        "/platform-admin/payment/diagnostics"
    )
    @roles_required(
        "admin"
    )
    def payment_diagnostics():

        provider = str(
            app.config.get(
                "PAYMENT_PROVIDER",
                "DEMO"
            )
        ).strip().upper()

        key_id = str(
            app.config.get(
                "RAZORPAY_KEY_ID",
                ""
            )
            or ""
        ).strip()

        key_secret = str(
            app.config.get(
                "RAZORPAY_KEY_SECRET",
                ""
            )
            or ""
        ).strip()

        webhook_secret = str(
            app.config.get(
                "RAZORPAY_WEBHOOK_SECRET",
                ""
            )
            or ""
        ).strip()

        key_mode = "UNKNOWN"

        if key_id.startswith("rzp_test_"):
            key_mode = "TEST"
        elif key_id.startswith("rzp_live_"):
            key_mode = "LIVE"

        return {
            "provider": provider,
            "razorpay": {
                "enabled": provider == "RAZORPAY",
                "key_id_configured": bool(key_id),
                "key_secret_configured": bool(key_secret),
                "webhook_secret_configured": bool(webhook_secret),
                "key_mode": key_mode,
                "credentials_complete": bool(
                    key_id and key_secret
                ),
                "message": (
                    "Razorpay Test Mode is configured."
                    if provider == "RAZORPAY"
                    and key_mode == "TEST"
                    and key_id
                    and key_secret
                    else
                    "Razorpay Live Mode is configured."
                    if provider == "RAZORPAY"
                    and key_mode == "LIVE"
                    and key_id
                    and key_secret
                    else
                    "Razorpay credentials are incomplete or the "
                    "Key ID mode cannot be detected."
                    if provider == "RAZORPAY"
                    else
                    "SmartServer is not currently using Razorpay."
                )
            }
        }


    # =================================================
    # DEMO PAYMENT CONFIRMATION
    # =================================================

    @app.route(
        "/payment/<int:reservation_id>/demo-confirm",
        methods=["POST"]
    )
    @roles_required(
        "customer"
    )
    def demo_payment_confirm(
        reservation_id
    ):

        if razorpay_enabled():
            abort(404)

        reservation = (
            Reservation.query
            .filter_by(
                id=reservation_id,
                customer_id=current_user.id
            )
            .first_or_404()
        )

        payment = reservation.payment

        if payment is None:
            abort(404)

        if payment.state == "PAID":
            return redirect(
                url_for(
                    "customer_dashboard"
                )
            )

        if reservation.state != "PENDING_PAYMENT":
            flash(
                "This reservation cannot be paid now."
            )
            return redirect(
                url_for(
                    "customer_dashboard"
                )
            )

        payment.state = "PAID"
        payment.verified = True
        payment.paid_at = utc_now()
        payment.gateway_payment_id = (
            "DEMO-PAY-"
            + uuid.uuid4().hex.upper()
        )
        payment.last_gateway_event = "payment.success"
        payment.last_gateway_event_at = utc_now()

        reservation.state = "CONFIRMED"

        if reservation.order_type == "TAKEAWAY":
            reservation.fulfillment_status = "AWAITING_PACK"
            create_takeaway_fulfillment(reservation)
            reservation.arrival_deadline = None
        else:
            grace_minutes = max(
                app.config.get(
                    "MIN_ARRIVAL_GRACE_MINUTES",
                    10
                ),
                reservation.restaurant.arrival_grace_minutes
            )

            reservation.arrival_deadline = (
                reservation.booking_time
                + timedelta(minutes=grace_minutes)
            )

        if payment.surcharge_amount and payment.surcharge_amount > Decimal("0.00"):
            current_surcharge = money(
                reservation.customer.food_surcharge_amount or Decimal("0.00")
            )
            reservation.customer.food_surcharge_amount = money(
                max(
                    Decimal("0.00"),
                    current_surcharge - money(payment.surcharge_amount)
                )
            )

        settlement = create_settlement_for_payment(
            payment
        )

        settlement.status = "PAID"
        settlement.provider_transfer_id = (
            "DEMO-SET-"
            + uuid.uuid4().hex.upper()
        )
        settlement.paid_at = utc_now()

        db.session.commit()

        flash(
            "Demo payment successful. Reservation confirmed."
        )

        return redirect(
            url_for(
                "customer_dashboard"
            )
        )


    # =================================================
    # TAKEAWAY OTP HANDOFF / CUSTOMER RECEIPT
    # =================================================

    @app.route(
        "/chef/order/<int:order_id>/handoff-verify",
        methods=["POST"]
    )
    @roles_required("chef")
    def chef_verify_takeaway_handoff(order_id):
        assignment = get_current_chef_assignment()
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Order.id == order_id,
                Reservation.restaurant_id == assignment.restaurant_id,
                Reservation.order_type == "TAKEAWAY"
            )
            .first_or_404()
        )
        reservation = order.reservation

        if reservation.takeaway_method == "RESTAURANT_DELIVERY":
            flash("Restaurant-delivery orders must be handed over by an approved delivery partner. The chef cannot complete the delivery handoff.")
            return redirect(url_for("chef_dashboard"))

        if order.state != "PACKED":
            flash("The packed food must be ready before customer handoff verification.")
            return redirect(url_for("chef_dashboard"))

        if order.handled_by_chef_id is not None and order.handled_by_chef_id != current_user.id:
            abort(403)

        if order.handled_by_chef_id is None:
            order.handled_by_chef_id = current_user.id
            order.handled_at = utc_now()

        otp = request.form.get("otp", "").strip()
        if not re.fullmatch(r"\d{6}", otp):
            flash("Enter the 6-digit SmartServer OTP shown to the customer.")
            return redirect(url_for("chef_dashboard"))

        if not reservation.fulfillment_otp_hash or not hmac.compare_digest(
            reservation.fulfillment_otp_hash,
            hash_fulfillment_otp(otp)
        ):
            flash("OTP verification failed. Do not hand over the packed food until the customer's SmartServer OTP is correct.")
            return redirect(url_for("chef_dashboard"))

        if reservation.handoff_verified_at is not None:
            flash("This order has already passed customer handoff verification.")
            return redirect(url_for("chef_dashboard"))

        reservation.handoff_verified_at = utc_now()
        reservation.fulfillment_status = "HANDED_TO_CUSTOMER"
        reservation.delivery_partner_user_id = current_user.id

        for reservation_order in reservation.orders:
            if reservation_order.state not in {"CANCELLED", "SERVED"}:
                previous_state = reservation_order.state
                reservation_order.state = "SERVED"
                db.session.add(
                    OrderStatusHistory(
                        order_id=reservation_order.id,
                        from_state=previous_state,
                        to_state="SERVED",
                        changed_by_user_id=current_user.id,
                        changed_by_role=current_user.role,
                        action="CUSTOMER_HANDOFF_OTP_VERIFIED",
                        changed_at=utc_now(),
                        note="Customer SmartServer OTP verified before food handoff."
                    )
                )

        create_notification(
            reservation.customer_id,
            "Food handoff verified",
            (
                f"SmartServer verified the OTP for order {reservation.reservation_code}. "
                "The packed food has been handed to you. Please confirm receipt in your dashboard."
            ),
            category="ORDER_FULFILLMENT"
        )
        db.session.commit()
        flash("Customer OTP verified successfully. Food can be handed to the exact customer who placed the order.")
        return redirect(url_for("chef_dashboard"))


    @app.route("/chef/order/<int:order_id>/handoff-verify-compat", methods=["POST"])
    @roles_required("chef", "owner")
    def verify_food_handoff(order_id):
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .join(Restaurant, Reservation.restaurant_id == Restaurant.id)
            .filter(Order.id == order_id)
            .first_or_404()
        )
        reservation = order.reservation
        if current_user.role == "chef":
            assignment = get_current_chef_assignment()
            if assignment.restaurant_id != reservation.restaurant_id:
                abort(403)
        elif reservation.restaurant.owner_id != current_user.id:
            abort(403)
        if reservation.order_type != "TAKEAWAY" or reservation.takeaway_method == "RESTAURANT_DELIVERY":
            flash("Only restaurant self-pickup takeaway orders can use chef/owner OTP handoff. Restaurant delivery must be completed by an approved delivery partner.", "error")
            return redirect(url_for("chef_dashboard") if current_user.role == "chef" else url_for("owner_restaurant_page", restaurant_id=reservation.restaurant_id))
        if order.state != "PACKED":
            flash("The food must be packed before customer handoff verification.", "error")
            return redirect(url_for("chef_dashboard") if current_user.role == "chef" else url_for("owner_restaurant_page", restaurant_id=reservation.restaurant_id))
        otp = request.form.get("otp", "").strip()
        if not reservation.fulfillment_otp_hash or not hmac.compare_digest(reservation.fulfillment_otp_hash, hash_fulfillment_otp(otp)):
            flash("Incorrect SmartServer OTP. Do not hand over the food.", "error")
            return redirect(url_for("chef_dashboard") if current_user.role == "chef" else url_for("owner_restaurant_page", restaurant_id=reservation.restaurant_id))
        reservation.handoff_verified_at = utc_now()
        reservation.fulfillment_status = "HANDED_TO_CUSTOMER"
        for reservation_order in reservation.orders:
            if reservation_order.state not in {"CANCELLED", "SERVED"}:
                previous_state = reservation_order.state
                reservation_order.state = "SERVED"
                db.session.add(OrderStatusHistory(order_id=reservation_order.id, from_state=previous_state, to_state="SERVED", changed_by_user_id=current_user.id, changed_by_role=current_user.role, action="CUSTOMER_HANDOFF_OTP_VERIFIED", changed_at=utc_now(), note="Customer SmartServer OTP verified before self-pickup handoff."))
        db.session.commit()
        flash("Customer OTP verified successfully. The packed food can be handed over.")
        return redirect(url_for("chef_dashboard") if current_user.role == "chef" else url_for("owner_restaurant_page", restaurant_id=reservation.restaurant_id))


    @app.route(
        "/customer/order/<int:reservation_id>/confirm-received",
        methods=["POST"]
    )
    @roles_required("customer")
    def customer_confirm_takeaway_received(reservation_id):
        reservation = (
            Reservation.query
            .filter_by(
                id=reservation_id,
                customer_id=current_user.id,
                order_type="TAKEAWAY"
            )
            .first_or_404()
        )

        if reservation.handoff_verified_at is None:
            flash("The restaurant must verify your SmartServer OTP before you can confirm receipt.")
            return redirect(url_for("customer_dashboard"))

        if reservation.customer_received_at is not None:
            flash("You already confirmed that this food was received.")
            return redirect(url_for("customer_dashboard"))

        reservation.customer_received_at = utc_now()
        reservation.fulfillment_status = "RECEIVED"
        reservation.state = "COMPLETED"
        db.session.commit()
        flash("Order receipt confirmed successfully. Thank you.")
        return redirect(url_for("customer_dashboard"))


    # =================================================
    # COMPLETE RESERVATION / RELEASE TABLE
    # =================================================

    @app.route(
        "/owner/reservation/<int:reservation_id>/complete",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def complete_reservation(reservation_id):

        reservation = db.session.get(
            Reservation,
            reservation_id
        )

        if reservation is None:
            abort(404)

        if reservation.restaurant.owner_id != current_user.id:
            abort(403)

        if reservation.state not in {
            "CONFIRMED",
            "CHECKED_IN"
        }:
            flash(
                "Only a confirmed or checked-in reservation can be completed."
            )
            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=reservation.restaurant_id
                )
            )

        reservation.state = "COMPLETED"
        reservation.released_at = utc_now()
        apply_release_consequences(reservation)

        for order in reservation.orders:
            if order.state in {
                "PENDING",
                "CONFIRMED",
                "PREPARING",
                "READY",
                "PACKED"
            }:
                order.state = "SERVED"

        db.session.commit()

        flash(
            "Reservation completed. The table is available again."
        )

        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=reservation.restaurant_id
            )
        )


    # =================================================
    # CHECK-IN
    # =================================================

    @app.route(
        "/reservation/<int:reservation_id>/check-in",
        methods=["POST"]
    )
    @roles_required(
        "customer",
        "owner"
    )
    def check_in(
        reservation_id
    ):

        process_expired_reservations()


        reservation = db.session.get(
            Reservation,
            reservation_id
        )


        if reservation is None:

            abort(404)


        if current_user.role == "customer":

            if (

                reservation.customer_id
                != current_user.id

            ):

                abort(403)


        if current_user.role == "owner":

            if (

                reservation.restaurant.owner_id
                != current_user.id

            ):

                abort(403)


        if reservation.state != "CONFIRMED":

            flash(
                "This reservation cannot be checked in."
            )

            return redirect(
                url_for(
                    "dashboard"
                )
            )


        if reservation.order_type == "TAKEAWAY":
            flash("Packed pickup/delivery orders do not require restaurant check-in. Use the OTP handoff flow instead.")
            if current_user.role == "owner":
                return redirect(
                    url_for(
                        "owner_restaurant_page",
                        restaurant_id=reservation.restaurant_id
                    )
                )
            return redirect(url_for("customer_dashboard"))


        if current_user.role == "customer":

            booking_time = reservation.booking_time

            if booking_time.tzinfo is None:
                booking_time = booking_time.replace(tzinfo=timezone.utc)

            if utc_now() < booking_time:
                local_booking_time = booking_time.astimezone(BUSINESS_TIMEZONE)
                flash(
                    "Check-in opens at "
                    + local_booking_time.strftime("%d %b %Y, %I:%M %p")
                    + " IST."
                )
                return redirect(url_for("customer_dashboard"))


        deadline = reservation.arrival_deadline

        if deadline is not None and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)

        if (

            deadline is not None

            and utc_now()
            > deadline

        ):

            process_expired_reservations()

            flash(
                "Arrival deadline has expired."
            )

            return redirect(
                url_for(
                    "dashboard"
                )
            )


        reservation.state = "CHECKED_IN"

        reservation.checked_in_at = utc_now()


        for order in reservation.orders:

            if order.state == "PENDING":

                order.state = "CONFIRMED"


        db.session.commit()


        flash(
            "Customer checked in successfully."
        )


        return redirect(
            url_for(
                "dashboard"
            )
        )


    # =================================================
    # OWNER DASHBOARD
    # =================================================

    @app.route(
        "/owner/dashboard"
    )
    @roles_required(
        "owner"
    )
    def owner_dashboard():

        restaurant = (

            Restaurant.query

            .filter_by(
                owner_id=current_user.id
            )

            .order_by(
                Restaurant.created_at.desc()
            )

            .first()

        )

        # -------------------------------------------------
        # NEW OWNER - NO RESTAURANT CREATED YET
        # -------------------------------------------------

        if not restaurant:

            return redirect(
                url_for(
                    "create_restaurant"
                )
            )

        # -------------------------------------------------
        # EXISTING OWNER - OPEN REAL RESTAURANT DASHBOARD
        # -------------------------------------------------

        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    # =================================================
    # CREATE RESTAURANT
    # =================================================

    @app.route(
        "/owner/restaurants/create",
        methods=[
            "GET",
            "POST"
        ]
    )
    @roles_required(
        "owner"
    )
    def create_restaurant():

        if request.method == "POST":

            name = request.form.get(
                "name",
                ""
            ).strip()


            city = request.form.get(
                "city",
                ""
            ).strip()


            address = request.form.get(
                "address",
                ""
            ).strip()

            owner_submitted_maps_url = request.form.get(
                "owner_submitted_maps_url",
                ""
            ).strip()


            phone = request.form.get(
                "phone",
                ""
            ).strip()

            owner_current_address = request.form.get(
                "owner_current_address",
                ""
            ).strip()
            owner_mobile = request.form.get("owner_mobile", "").strip()
            latitude_text = request.form.get("latitude", "").strip()
            longitude_text = request.form.get("longitude", "").strip()

            try:
                owner_latitude = Decimal(latitude_text)
                owner_longitude = Decimal(longitude_text)
                if not (Decimal("-90") <= owner_latitude <= Decimal("90")):
                    raise ValueError
                if not (Decimal("-180") <= owner_longitude <= Decimal("180")):
                    raise ValueError
            except Exception:
                flash("Enter valid restaurant latitude and longitude from the exact Google Maps pin.", "error")
                return redirect(url_for("create_restaurant"))

            if (

                not name

                or not city

                or not address

                or not phone

                or not owner_current_address
                or not owner_mobile
                or not owner_submitted_maps_url

            ):

                flash(
                    "Please fill all required restaurant details, including your current residential/hostel address."
                )

                return redirect(
                    url_for(
                        "create_restaurant"
                    )
                )

            if not re.match(r"^https?://(maps\.app\.goo\.gl/|maps\.google\.com/|www\.google\.com/maps/|google\.com/maps/)", owner_submitted_maps_url, re.IGNORECASE):
                flash("Please paste a valid Google Maps share link for this restaurant.")
                return redirect(url_for("create_restaurant"))

            restaurant = Restaurant(

                owner_id=current_user.id,

                name=name,

                city=city,

                address=address,

                phone=phone,
                owner_mobile=owner_mobile,
                latitude=owner_latitude,
                longitude=owner_longitude,

                owner_current_address=owner_current_address or None,

                owner_submitted_maps_url=owner_submitted_maps_url,

                description=request.form.get(
                    "description",
                    ""
                ).strip(),

                cuisine=request.form.get(
                    "cuisine",
                    ""
                ).strip(),

                image_url=request.form.get(
                    "image_url",
                    ""
                ).strip(),

                approved=False,

                active=True,

                arrival_grace_minutes=10,

                commission_percent=Decimal("2.50"),

                payment_account_verified=False,

                payment_account_status="NOT_STARTED"

            )


            try:

                db.session.add(
                    restaurant
                )

                db.session.commit()


            except Exception:

                db.session.rollback()

                flash(
                    "Unable to create restaurant."
                )

                return redirect(
                    url_for(
                        "create_restaurant"
                    )
                )


            flash(
                "Restaurant submitted for admin verification."
            )


            return redirect(
                url_for(
                    "owner_dashboard"
                )
            )


        return render_template(
            "create_restaurant.html"
        )


    # =================================================
    # OWNER RESTAURANT PAGE
    # =================================================


    @app.route("/owner/restaurant/<int:restaurant_id>/request-online-verification", methods=["POST"])
    @roles_required("owner")
    def request_online_verification(restaurant_id):
        """Let an already-created restaurant request admin review for online orders again."""
        restaurant = get_owner_restaurant(restaurant_id)

        if restaurant.map_verification_status == "PENDING":
            flash("Your restaurant is already waiting for admin review for online ordering.", "info")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        # Require the same evidence used by the original owner application.
        missing = []
        if not restaurant.owner_mobile:
            missing.append("owner mobile number")
        if not restaurant.owner_current_address:
            missing.append("owner residential address")
        if not restaurant.owner_submitted_maps_url:
            missing.append("restaurant Google Maps link")
        if restaurant.latitude is None or restaurant.longitude is None:
            missing.append("restaurant map coordinates")
        if missing:
            flash("Please update your owner profile/application with: " + ", ".join(missing) + ". Contact support if these details cannot be edited.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        # Keep the existing restaurant approval and at-restaurant/offline flow intact.
        # Only the map-verification flag controls online packed/delivery availability.
        restaurant.map_verification_status = "PENDING"
        restaurant.map_verified_at = None
        restaurant.map_verified_by_admin_id = None
        restaurant.map_verification_evidence_url = None
        restaurant.map_verified_address = None
        restaurant.map_verification_note = "Owner requested admin re-review to unlock online packed ordering."
        db.session.commit()
        flash("Your restaurant has been resubmitted for admin review. Online packed pickup/delivery will unlock after approval.", "success")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    @app.route("/owner/restaurant/<int:restaurant_id>/profile-change", methods=["POST"])
    @roles_required("owner")
    def submit_restaurant_profile_change(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        pending = RestaurantProfileChange.query.filter_by(restaurant_id=restaurant.id, status="PENDING").first()
        if pending is not None:
            flash("You already have a restaurant profile change waiting for admin approval.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")
        change = RestaurantProfileChange(
            restaurant_id=restaurant.id,
            owner_id=current_user.id,
            name=request.form.get("name", "").strip(),
            city=request.form.get("city", "").strip(),
            address=request.form.get("address", "").strip(),
            phone=request.form.get("phone", "").strip(),
            cuisine=request.form.get("cuisine", "").strip(),
            description=request.form.get("description", "").strip(),
            image_url=request.form.get("image_url", "").strip(),
            owner_note=request.form.get("owner_note", "").strip(),
            status="PENDING"
        )
        if not change.name or not change.city or not change.address or not change.phone:
            flash("Restaurant name, city, address and contact number are required for a profile change request.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")
        db.session.add(change)
        db.session.commit()
        flash("Restaurant profile changes were submitted for platform-admin approval.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")


    @app.route("/owner/restaurant/<int:restaurant_id>/google-maps-link", methods=["POST"])
    @roles_required("owner")
    def update_owner_restaurant_maps_link(restaurant_id):
        """Save the restaurant's exact Google Maps share link from its profile section."""
        restaurant = get_owner_restaurant(restaurant_id)
        maps_url = request.form.get("owner_submitted_maps_url", "").strip()

        if not maps_url:
            flash("Please paste the Google Maps share link for your restaurant.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")

        if not re.match(
            r"^https?://(maps\.app\.goo\.gl/|maps\.google\.com/|www\.google\.com/maps/|google\.com/maps/)",
            maps_url,
            re.IGNORECASE,
        ):
            flash("Please enter a valid Google Maps share link (maps.app.goo.gl or google.com/maps).", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")

        old_url = (restaurant.owner_submitted_maps_url or "").strip()
        if old_url != maps_url:
            restaurant.owner_submitted_maps_url = maps_url
            # A changed/missing owner-supplied map link must be reviewed again.
            # Do not change restaurant approval or disable at-restaurant ordering.
            restaurant.map_verification_status = "PENDING"
            restaurant.map_verified_at = None
            restaurant.map_verified_by_admin_id = None
            restaurant.map_verification_evidence_url = None
            restaurant.map_verified_address = None
            restaurant.map_verification_note = "Owner updated the Google Maps link from the restaurant profile; admin review is required."
            db.session.commit()
            flash("Google Maps link saved. Your restaurant is now in the admin review queue for online-service verification.", "success")
        else:
            flash("Your Google Maps link is already up to date.", "info")

        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#restaurant-profile")


    @app.route("/owner/restaurant/<int:restaurant_id>/owner-address", methods=["POST"])
    @roles_required("owner")
    def update_owner_current_address(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        owner_current_address = request.form.get("owner_current_address", "").strip()
        if not owner_current_address:
            flash("Please enter your current residential/hostel address for manual admin verification.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#owner-address")
        restaurant.owner_current_address = owner_current_address
        restaurant.owner_address_verification_status = "PENDING"
        restaurant.owner_address_verified_at = None
        restaurant.owner_address_verified_by_admin_id = None
        restaurant.owner_address_verified_text = None
        db.session.commit()
        flash("Your current address was saved. The platform admin can compare it during manual verification.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#owner-address")


    @app.route(
        "/owner/restaurant/<int:restaurant_id>"
    )
    @roles_required(
        "owner"
    )
    def owner_restaurant_page(
        restaurant_id
    ):

        restaurant = get_owner_restaurant(restaurant_id)

        # Always process automatic no-shows and completed dining sessions
        # before calculating live table/dashboard numbers.
        process_expired_reservations()

        menu_items = (
            MenuItem.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(MenuItem.category, MenuItem.name)
            .all()
        )

        tables = (
            RestaurantTable.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(RestaurantTable.table_name)
            .all()
        )

        # -------------------------------------------------
        # LIVE TABLE STATUS
        # -------------------------------------------------
        table_statuses = {}

        for restaurant_table in tables:
            active_reservation = (
                Reservation.query
                .filter(
                    Reservation.table_id == restaurant_table.id,
                    Reservation.state.in_(
                        [
                            "PENDING_PAYMENT",
                            "CONFIRMED",
                            "CHECKED_IN"
                        ]
                    )
                )
                .order_by(Reservation.booking_time.asc())
                .first()
            )

            if active_reservation is None:
                table_statuses[restaurant_table.id] = "AVAILABLE"
            elif active_reservation.state == "PENDING_PAYMENT":
                table_statuses[restaurant_table.id] = "PAYMENT_PENDING"
            elif active_reservation.state == "CHECKED_IN":
                table_statuses[restaurant_table.id] = "OCCUPIED"
            else:
                table_statuses[restaurant_table.id] = "RESERVED"

        # -------------------------------------------------
        # DATE SEARCH / DAILY OWNER LEDGER
        # -------------------------------------------------
        business_timezone = timezone(timedelta(hours=5, minutes=30))
        business_today = utc_now().astimezone(business_timezone).date()

        requested_date_text = request.args.get(
            "date",
            ""
        ).strip()

        try:
            selected_date = (
                datetime.strptime(
                    requested_date_text,
                    "%Y-%m-%d"
                ).date()
                if requested_date_text
                else business_today
            )
        except ValueError:
            selected_date = business_today

        local_start = datetime.combine(
            selected_date,
            datetime.min.time(),
            tzinfo=business_timezone
        )
        local_end = local_start + timedelta(days=1)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = local_end.astimezone(timezone.utc)

        previous_date = selected_date - timedelta(days=1)
        next_date = selected_date + timedelta(days=1)
        transaction_query = request.args.get(
            "q",
            ""
        ).strip()

        # Reservations booked on the selected business date.
        daily_reservations_query = (
            Reservation.query
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end
            )
        )

        daily_reservation_count = daily_reservations_query.count()

        daily_customer_count = (
            db.session.query(
                func.count(
                    func.distinct(Reservation.customer_id)
                )
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end
            )
            .scalar()
            or 0
        )

        daily_completed_count = (
            db.session.query(func.count(Reservation.id))
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end,
                Reservation.state == "COMPLETED"
            )
            .scalar()
            or 0
        )

        daily_no_show_count = (
            db.session.query(func.count(Reservation.id))
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end,
                Reservation.state == "NO_SHOW"
            )
            .scalar()
            or 0
        )

        daily_order_count = (
            db.session.query(func.count(Order.id))
            .join(
                Reservation,
                Order.reservation_id == Reservation.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end
            )
            .scalar()
            or 0
        )

        # Money is counted from verified PAID transactions only.
        daily_paid_payments = (
            Payment.query
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
        )

        daily_transaction_count = daily_paid_payments.count()

        daily_gross_total = (
            db.session.query(
                func.coalesce(func.sum(Payment.gross_amount), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )

        daily_commission_total = (
            db.session.query(
                func.coalesce(func.sum(Payment.platform_commission), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )

        daily_restaurant_net = (
            db.session.query(
                func.coalesce(func.sum(Payment.restaurant_net_amount), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )

        daily_average_bill = (
            money(daily_gross_total / daily_transaction_count)
            if daily_transaction_count
            else Decimal("0.00")
        )

        daily_pending_payment_count = (
            Reservation.query
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.booking_time >= utc_start,
                Reservation.booking_time < utc_end,
                Reservation.state == "PENDING_PAYMENT"
            )
            .count()
        )

        # -------------------------------------------------
        # ALL-TIME TOTALS
        # -------------------------------------------------
        all_paid_filter = (
            Reservation.restaurant_id == restaurant.id,
            Payment.state == "PAID",
            Payment.verified.is_(True)
        )

        all_time_transaction_count = (
            Payment.query
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(*all_paid_filter)
            .count()
        )

        all_time_gross_total = (
            db.session.query(
                func.coalesce(func.sum(Payment.gross_amount), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(*all_paid_filter)
            .scalar()
            or Decimal("0.00")
        )

        all_time_commission_total = (
            db.session.query(
                func.coalesce(func.sum(Payment.platform_commission), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(*all_paid_filter)
            .scalar()
            or Decimal("0.00")
        )

        all_time_restaurant_net = (
            db.session.query(
                func.coalesce(func.sum(Payment.restaurant_net_amount), 0)
            )
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .filter(*all_paid_filter)
            .scalar()
            or Decimal("0.00")
        )

        total_paid_out = (
            db.session.query(
                func.coalesce(func.sum(CommissionPayout.amount), 0)
            )
            .filter(
                CommissionPayout.restaurant_id == restaurant.id,
                CommissionPayout.owner_id == current_user.id,
                CommissionPayout.status == "PAID"
            )
            .scalar()
            or Decimal("0.00")
        )

        # -------------------------------------------------
        # SEARCHABLE TRANSACTION HISTORY
        # -------------------------------------------------
        transaction_results_query = (
            Payment.query
            .join(
                Reservation,
                Payment.reservation_id == Reservation.id
            )
            .join(
                User,
                Reservation.customer_id == User.id
            )
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
        )

        if transaction_query:
            search_pattern = f"%{transaction_query}%"
            transaction_results_query = transaction_results_query.filter(
                (Reservation.reservation_code.ilike(search_pattern))
                | (User.full_name.ilike(search_pattern))
                | (User.email.ilike(search_pattern))
                | (Payment.gateway_payment_id.ilike(search_pattern))
                | (Payment.provider_reference.ilike(search_pattern))
            )

        transaction_results = (
            transaction_results_query
            .order_by(Payment.paid_at.desc())
            .limit(100)
            .all()
        )

        # -------------------------------------------------
        # EXISTING OWNER FEATURES
        # -------------------------------------------------
        reservations = (
            Reservation.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(Reservation.booking_time.desc())
            .limit(100)
            .all()
        )

        orders = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(Reservation.restaurant_id == restaurant.id)
            .order_by(Order.created_at.desc())
            .all()
        )

        donations = (
            Donation.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(Donation.created_at.desc())
            .limit(50)
            .all()
        )

        settlements = (
            RestaurantSettlement.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(RestaurantSettlement.created_at.desc())
            .limit(100)
            .all()
        )

        chefs = (
            ChefAssignment.query
            .filter_by(restaurant_id=restaurant.id)
            .join(User, ChefAssignment.user_id == User.id)
            .order_by(ChefAssignment.created_at.desc())
            .all()
        )

        delivery_partners = (
            DeliveryPartnerAssignment.query
            .filter_by(restaurant_id=restaurant.id)
            .join(User, DeliveryPartnerAssignment.user_id == User.id)
            .order_by(DeliveryPartnerAssignment.created_at.desc())
            .all()
        )

        pending_profile_change = None
        try:
            pending_profile_change = RestaurantProfileChange.query.filter_by(
                restaurant_id=restaurant.id,
                status="PENDING"
            ).order_by(RestaurantProfileChange.created_at.desc()).first()
        except NameError:
            pending_profile_change = None

        active_bookings = (
            Reservation.query
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.state.in_(
                    [
                        "CONFIRMED",
                        "CHECKED_IN"
                    ]
                )
            )
            .count()
        )

        total_orders = (
            Order.query
            .join(Reservation)
            .filter(
                Reservation.restaurant_id == restaurant.id
            )
            .count()
        )

        total_restaurant_earnings = all_time_restaurant_net

        payout_business_date = business_today

        existing_today_payout = (
            CommissionPayout.query
            .filter_by(
                restaurant_id=restaurant.id,
                business_date=payout_business_date
            )
            .filter(CommissionPayout.status.in_(["CREATED", "PROCESSING"]))
            .order_by(CommissionPayout.created_at.desc())
            .first()
        )

        total_commission_paid_today = (
            db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
            .filter(
                CommissionPayout.restaurant_id == restaurant.id,
                CommissionPayout.business_date == payout_business_date,
                CommissionPayout.status == "PAID"
            )
            .scalar()
            or Decimal("0.00")
        )
        total_commission_paid_today = money(total_commission_paid_today)

        daily_extra_charge_due = (
            daily_owner_extra_charge_due(restaurant.id, utc_start, utc_end)
            if restaurant.admin_charge_collection_enabled
            else Decimal("0.00")
        )

        total_owner_due_today = money(
            money(daily_commission_total) + money(daily_extra_charge_due)
        )

        all_time_commission_due, all_time_late_charge_due, all_time_owner_due = (
            all_time_owner_commission_due(restaurant)
        )
        all_time_owner_due = money(all_time_owner_due + daily_extra_charge_due)

        all_time_commission_paid = money(total_paid_out)

        all_time_owner_remaining = money(
            max(
                all_time_owner_due - all_time_commission_paid,
                Decimal("0.00")
            )
        )

        # The payment button now works against the complete historical
        # outstanding balance. Therefore an unpaid ₹1 from yesterday is
        # automatically carried into today's owner payment requirement.
        payable_commission_today = all_time_owner_remaining

        platform_collaborations = (
            RestaurantPlatformCollaboration.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(RestaurantPlatformCollaboration.platform.asc())
            .all()
        )

        owner_notifications = (
            Notification.query
            .filter_by(user_id=current_user.id, is_read=False)
            .order_by(Notification.created_at.desc())
            .limit(10)
            .all()
        )

        recent_commission_payouts = (
            CommissionPayout.query
            .filter_by(restaurant_id=restaurant.id)
            .order_by(CommissionPayout.created_at.desc())
            .limit(10)
            .all()
        )

        return render_template(
            "owner_restaurant.html",
            restaurant=restaurant,
            menu_items=menu_items,
            tables=tables,
            table_statuses=table_statuses,
            reservations=reservations,
            orders=orders,
            chefs=chefs,
            delivery_partners=delivery_partners,
            pending_profile_change=pending_profile_change,
            donations=donations,
            settlements=settlements,
            active_bookings=active_bookings,
            total_orders=total_orders,
            total_restaurant_earnings=total_restaurant_earnings,
            selected_date=selected_date.isoformat(),
            selected_date_label=selected_date.strftime("%d %b %Y"),
            previous_date=previous_date.isoformat(),
            next_date=next_date.isoformat(),
            business_today=business_today.isoformat(),
            transaction_query=transaction_query,
            daily_reservation_count=daily_reservation_count,
            daily_customer_count=daily_customer_count,
            daily_completed_count=daily_completed_count,
            daily_no_show_count=daily_no_show_count,
            daily_order_count=daily_order_count,
            daily_transaction_count=daily_transaction_count,
            daily_gross_total=money(daily_gross_total),
            daily_commission_total=money(daily_commission_total),
            daily_restaurant_net=money(daily_restaurant_net),
            daily_average_bill=money(daily_average_bill),
            daily_pending_payment_count=daily_pending_payment_count,
            all_time_transaction_count=all_time_transaction_count,
            all_time_gross_total=money(all_time_gross_total),
            all_time_commission_total=money(all_time_commission_total),
            all_time_restaurant_net=money(all_time_restaurant_net),
            total_paid_out=money(total_paid_out),
            payout_business_date=payout_business_date,
            payable_commission_today=payable_commission_today,
            total_commission_paid_today=total_commission_paid_today,
            daily_extra_charge_due=money(daily_extra_charge_due),
            total_owner_due_today=total_owner_due_today,
            all_time_commission_due=money(all_time_commission_due),
            all_time_late_charge_due=money(all_time_late_charge_due),
            all_time_owner_due=money(all_time_owner_due),
            all_time_owner_remaining=money(all_time_owner_remaining),
            admin_charge_collection_enabled=bool(restaurant.admin_charge_collection_enabled),
            existing_today_payout=existing_today_payout,
            recent_commission_payouts=recent_commission_payouts,
            owner_notifications=owner_notifications,
            transaction_results=transaction_results,
            restaurant_photos=restaurant.photos,
            platform_collaborations=platform_collaborations
        )


        # =================================================
        # UPDATE ARRIVAL TIME
        # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/arrival-time",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def update_arrival_time(
        restaurant_id
    ):

        restaurant = (
            get_owner_restaurant(
                restaurant_id
            )
        )


        minutes = request.form.get(
            "minutes",
            type=int
        )


        minimum = app.config.get(
            "MIN_ARRIVAL_GRACE_MINUTES",
            10
        )


        if (

            minutes is None

            or minutes < minimum

        ):

            flash(
                f"Arrival time cannot be less than "
                f"{minimum} minutes."
            )

            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )


        restaurant.arrival_grace_minutes = minutes

        db.session.commit()


        flash(
            "Arrival time updated."
        )


        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    # =================================================
    # OWNER RESTAURANT OPERATING HOURS / MANUAL CONTROL
    # =================================================

    @app.route("/owner/restaurant/<int:restaurant_id>/operating-hours", methods=["POST"])
    @roles_required("owner")
    def update_restaurant_operating_hours(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        opening_time = request.form.get("opening_time", "").strip()
        closing_time = request.form.get("closing_time", "").strip()
        try:
            datetime.strptime(opening_time, "%H:%M")
            datetime.strptime(closing_time, "%H:%M")
        except ValueError:
            flash("Please choose valid opening and closing times.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))
        restaurant.opening_time = opening_time
        restaurant.closing_time = closing_time
        db.session.commit()
        flash(f"Restaurant hours saved: {opening_time} to {closing_time}.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    @app.route("/owner/restaurant/<int:restaurant_id>/deactivate", methods=["POST"])
    @roles_required("owner")
    def owner_deactivate_restaurant(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        restaurant.active = False
        db.session.commit()
        flash(f'"{restaurant.name}" is now manually deactivated. Customers cannot reserve or place online orders until you activate it again.')
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    @app.route("/owner/restaurant/<int:restaurant_id>/activate", methods=["POST"])
    @roles_required("owner")
    def owner_activate_restaurant(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        if not restaurant.approved:
            flash("The restaurant must be approved by the platform admin before it can be activated.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))
        restaurant.active = True
        db.session.commit()
        flash(f'"{restaurant.name}" is active again.')
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    # =================================================
    # OWNER DELIVERY CHARGE SETTINGS
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/delivery-settings",
        methods=["POST"]
    )
    @roles_required("owner")
    def update_delivery_settings(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        amount = parse_decimal(
            request.form.get("delivery_charge_per_km", "0")
        )
        if amount is None or amount < Decimal("0.00"):
            flash("Enter a valid delivery charge per kilometer.")
            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )

        restaurant.delivery_charge_per_km = money(amount)
        db.session.commit()
        flash(
            f"Restaurant delivery charge updated to ₹{money(amount):.2f} per Google Maps route kilometer."
        )
        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-settings-legacy", methods=["POST"])
    @roles_required("owner")
    def update_restaurant_delivery_settings(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        amount = parse_decimal(request.form.get("delivery_charge_per_km", "0"))
        if amount is None or amount < Decimal("0.00"):
            flash("Enter a valid delivery charge per kilometer.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))
        restaurant.delivery_charge_per_km = money(amount)
        db.session.commit()
        flash(f"Restaurant delivery charge updated to ₹{money(amount):.2f} per Google Maps route kilometer.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    # =================================================
    # ADD MENU ITEM
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/menu/add",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def add_menu_item(
        restaurant_id
    ):

        restaurant = (
            get_owner_restaurant(
                restaurant_id
            )
        )


        name = request.form.get(
            "name",
            ""
        ).strip()


        price = parse_decimal(
            request.form.get(
                "price",
                ""
            )
        )


        if (

            not name

            or price is None

            or price <= 0

        ):

            flash(
                "Valid food name and price are required."
            )

            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )


        menu_item = MenuItem(

            restaurant_id=restaurant.id,

            name=name,

            description=request.form.get(
                "description",
                ""
            ).strip(),

            price=money(
                price
            ),

            category=(

                request.form.get(
                    "category",
                    "General"
                ).strip()

                or "General"

            ),

            compartment=(

                request.form.get(
                    "compartment",
                    "General"
                ).strip()

                or "General"

            ),

            available=True,
            image_url=""

        )


        if request.files.get("food_photo") and request.files["food_photo"].filename:
            try:
                menu_item.image_url = save_uploaded_image(request.files["food_photo"], f"food_new_{restaurant.id}")
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#menu")

        db.session.add(
            menu_item
        )

        db.session.commit()


        flash(
            "Food item added successfully."
        )


        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    # =================================================
    # TOGGLE MENU ITEM
    # =================================================

    @app.route(
        "/owner/menu/<int:menu_item_id>/toggle",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def toggle_menu_item(
        menu_item_id
    ):

        menu_item = (

            MenuItem.query

            .join(
                Restaurant
            )

            .filter(

                MenuItem.id
                == menu_item_id,

                Restaurant.owner_id
                == current_user.id

            )

            .first_or_404()

        )


        menu_item.available = (
            not menu_item.available
        )


        db.session.commit()


        flash(
            "Menu item availability updated."
        )


        return redirect(
            url_for(

                "owner_restaurant_page",

                restaurant_id=(
                    menu_item.restaurant_id
                )

            )
        )


    # =================================================
    # ADD RESTAURANT TABLE
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/table/add",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def add_restaurant_table(
        restaurant_id
    ):

        restaurant = get_owner_restaurant(
            restaurant_id
        )

        # Keep the original WOW dashboard frontend unchanged.
        # Current frontend uses table_number + quantity. Older versions
        # used table_name + capacity. Accept both so no dashboard version
        # can silently lose the owner's custom table name.
        table_name = request.form.get(
            "table_name",
            ""
        ).strip()

        if not table_name:
            table_name = request.form.get(
                "table_number",
                ""
            ).strip()

        capacity_text = request.form.get(
            "capacity",
            ""
        ).strip()

        if not capacity_text:
            capacity_text = request.form.get(
                "quantity",
                ""
            ).strip()

        try:
            capacity = int(capacity_text)
        except (TypeError, ValueError):
            capacity = None

        if not table_name:
            flash(
                "Please enter a valid table number/name."
            )
            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )

        if capacity is None or capacity <= 0:
            flash(
                "Please enter a valid table capacity."
            )
            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )

        existing_table = (
            RestaurantTable.query
            .filter_by(
                restaurant_id=restaurant.id,
                table_name=table_name
            )
            .first()
        )

        if existing_table:
            flash(
                "This table number/name already exists."
            )
            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )

        availability_mode = request.form.get("availability_mode", "REGULAR").upper()
        availability_mode = "SECTION" if availability_mode == "SECTION" else "REGULAR"
        section_name = request.form.get("section_name", "").strip() if availability_mode == "SECTION" else ""
        section_start_time = request.form.get("section_start_time", "").strip() if availability_mode == "SECTION" else None
        section_end_time = request.form.get("section_end_time", "").strip() if availability_mode == "SECTION" else None
        if availability_mode == "SECTION" and (not section_start_time or not section_end_time):
            flash("For a section table, start and end time are required.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#tables")

        table = RestaurantTable(
            restaurant_id=restaurant.id,
            table_name=table_name,
            capacity=capacity,
            active=True,
            availability_mode=availability_mode,
            section_name=section_name,
            section_start_time=section_start_time,
            section_end_time=section_end_time
        )

        db.session.add(
            table
        )
        db.session.commit()

        flash(
            "Restaurant table added successfully."
        )

        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    # =================================================
    # CREATE DONATION
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/donation/create",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def create_restaurant_donation(
        restaurant_id
    ):

        restaurant = (
            get_owner_restaurant(
                restaurant_id
            )
        )


        description = request.form.get(
            "description",
            ""
        ).strip()


        quantity_text = request.form.get(
            "quantity_text",
            ""
        ).strip()

        collection_start_text = request.form.get(
            "collection_start_at",
            ""
        ).strip()

        collection_end_text = request.form.get(
            "collection_end_at",
            ""
        ).strip()


        if (

            not description

            or not quantity_text

            or not collection_start_text

            or not collection_end_text

        ):

            flash(
                "Food description and quantity are required."
            )

            return redirect(
                url_for(
                    "owner_restaurant_page",
                    restaurant_id=restaurant.id
                )
            )


        try:
            collection_start_at = datetime.fromisoformat(collection_start_text)
            collection_end_at = datetime.fromisoformat(collection_end_text)
            if collection_start_at.tzinfo is None:
                collection_start_at = collection_start_at.replace(tzinfo=BUSINESS_TIMEZONE)
            if collection_end_at.tzinfo is None:
                collection_end_at = collection_end_at.replace(tzinfo=BUSINESS_TIMEZONE)
            collection_start_at = collection_start_at.astimezone(timezone.utc)
            collection_end_at = collection_end_at.astimezone(timezone.utc)
        except ValueError:
            flash("Enter a valid donation collection time slot.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        if collection_end_at <= collection_start_at or collection_end_at <= utc_now():
            flash("Donation collection end time must be after the start time and in the future.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        donation = Donation(

            restaurant_id=restaurant.id,

            description=description,

            quantity_text=quantity_text,

            collection_start_at=collection_start_at,

            collection_end_at=collection_end_at,

            status="AVAILABLE"

        )


        db.session.add(
            donation
        )

        db.session.commit()


        flash(
            "Food donation is now available."
        )


        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            )
        )


    # =================================================
    # CHEF MANAGEMENT - OWNER CONTROLLED
    # =================================================

    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-order/<int:order_id>/assign-partner", methods=["POST"])
    @roles_required("owner")
    def owner_assign_delivery_partner(restaurant_id, order_id):
        restaurant = get_owner_restaurant(restaurant_id)
        partner_user_id = request.form.get("delivery_partner_user_id", type=int)
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Order.id == order_id,
                Reservation.restaurant_id == restaurant.id,
                Reservation.order_type == "TAKEAWAY",
                Reservation.takeaway_method == "RESTAURANT_DELIVERY"
            )
            .first_or_404()
        )
        assignment = DeliveryPartnerAssignment.query.filter_by(
            restaurant_id=restaurant.id,
            user_id=partner_user_id,
            status="APPROVED"
        ).first() if partner_user_id else None
        if assignment is None:
            flash("Select an approved delivery partner for this restaurant.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#delivery-partners")
        if order.state != "PACKED":
            flash("The delivery partner can only be sent after the kitchen has packed the order.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))
        order.reservation.delivery_partner_user_id = assignment.user_id
        order.reservation.fulfillment_status = "OUT_FOR_DELIVERY"
        create_notification(
            assignment.user_id,
            "Restaurant delivery assigned",
            f"{restaurant.name} assigned you to deliver order {order.reservation.reservation_code}. Verify the customer's SmartServer OTP at physical handover.",
            category="DELIVERY_PARTNER"
        )
        db.session.commit()
        flash(f"Delivery partner {assignment.user.full_name} has been sent for order {order.reservation.reservation_code}.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))


    # =================================================
    # OWNER DELIVERY PARTNER APPROVAL
    # =================================================

    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-partner/<int:assignment_id>/approve", methods=["POST"])
    @roles_required("owner")
    def approve_restaurant_delivery_partner(restaurant_id, assignment_id):
        restaurant = get_owner_restaurant(restaurant_id)
        assignment = DeliveryPartnerAssignment.query.filter_by(id=assignment_id, restaurant_id=restaurant.id).first_or_404()
        assignment.status = "APPROVED"
        assignment.approved_at = utc_now()
        assignment.user.active = True
        assignment.user.role = "delivery_partner"
        db.session.commit()
        create_notification(assignment.user.id, "Delivery partner approved", f"{restaurant.name} approved you as a delivery partner. You can now take assigned restaurant-delivery orders.", category="DELIVERY_PARTNER")
        flash(f"Delivery partner {assignment.user.full_name} approved for {restaurant.name}.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#delivery-partners")


    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-partner/<int:assignment_id>/reject", methods=["POST"])
    @roles_required("owner")
    def reject_restaurant_delivery_partner(restaurant_id, assignment_id):
        restaurant = get_owner_restaurant(restaurant_id)
        assignment = DeliveryPartnerAssignment.query.filter_by(id=assignment_id, restaurant_id=restaurant.id).first_or_404()
        assignment.status = "REJECTED"
        db.session.commit()
        flash(f"Delivery partner {assignment.user.full_name} was rejected for {restaurant.name}.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#delivery-partners")


    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-partner/<int:assignment_id>/unapprove", methods=["POST"])
    @roles_required("owner")
    def unapprove_restaurant_delivery_partner(restaurant_id, assignment_id):
        restaurant = get_owner_restaurant(restaurant_id)
        assignment = DeliveryPartnerAssignment.query.filter_by(id=assignment_id, restaurant_id=restaurant.id).first_or_404()
        assignment.status = "SUSPENDED"
        # Clear only delivery-partner links belonging to this suspended account.
        db.session.execute(
            text("UPDATE reservations SET delivery_partner_user_id = NULL WHERE restaurant_id = :rid AND delivery_partner_user_id = :uid AND order_type = 'TAKEAWAY'"),
            {"rid": restaurant.id, "uid": assignment.user_id}
        )
        db.session.commit()
        create_notification(assignment.user.id, "Delivery partner access suspended", f"{restaurant.name} removed your delivery-partner approval. You cannot take new delivery orders until approved again.", category="DELIVERY_PARTNER")
        flash(f"Delivery partner {assignment.user.full_name} is unapproved and cannot take new delivery orders.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#delivery-partners")


    @app.route("/owner/restaurant/<int:restaurant_id>/delivery-partner/<int:assignment_id>/reactivate", methods=["POST"])
    @roles_required("owner")
    def reactivate_restaurant_delivery_partner(restaurant_id, assignment_id):
        restaurant = get_owner_restaurant(restaurant_id)
        assignment = DeliveryPartnerAssignment.query.filter_by(id=assignment_id, restaurant_id=restaurant.id).first_or_404()
        assignment.status = "APPROVED"
        assignment.approved_at = assignment.approved_at or utc_now()
        assignment.user.active = True
        db.session.commit()
        flash(f"Delivery partner {assignment.user.full_name} is active again.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#delivery-partners")


    @app.route(
        "/owner/restaurant/<int:restaurant_id>/chef/<int:assignment_id>/approve",
        methods=["POST"]
    )
    @roles_required("owner")
    def approve_restaurant_chef(restaurant_id, assignment_id):

        restaurant = get_owner_restaurant(restaurant_id)
        assignment = (
            ChefAssignment.query
            .filter_by(
                id=assignment_id,
                restaurant_id=restaurant.id
            )
            .first_or_404()
        )

        assignment.status = "APPROVED"
        assignment.approved_at = utc_now()
        assignment.user.active = True
        assignment.user.role = "chef"
        db.session.commit()

        flash(f"Chef {assignment.user.full_name} approved. Kitchen access is now active.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#chefs")


    @app.route(
        "/owner/restaurant/<int:restaurant_id>/chef/<int:assignment_id>/reject",
        methods=["POST"]
    )
    @roles_required("owner")
    def reject_restaurant_chef(restaurant_id, assignment_id):

        restaurant = get_owner_restaurant(restaurant_id)
        assignment = (
            ChefAssignment.query
            .filter_by(
                id=assignment_id,
                restaurant_id=restaurant.id
            )
            .first_or_404()
        )

        assignment.status = "REJECTED"
        assignment.user.active = False
        db.session.commit()

        flash(f"Chef {assignment.user.full_name} was rejected and kitchen access is disabled.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#chefs")


    @app.route(
        "/owner/restaurant/<int:restaurant_id>/chef/<int:assignment_id>/suspend",
        methods=["POST"]
    )
    @roles_required("owner")
    def suspend_restaurant_chef(restaurant_id, assignment_id):

        restaurant = get_owner_restaurant(restaurant_id)
        assignment = (
            ChefAssignment.query
            .filter_by(
                id=assignment_id,
                restaurant_id=restaurant.id
            )
            .first_or_404()
        )

        assignment.status = "SUSPENDED"
        assignment.user.active = False
        db.session.commit()

        flash(f"Chef {assignment.user.full_name} has been suspended.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#chefs")


    @app.route(
        "/owner/restaurant/<int:restaurant_id>/chef/<int:assignment_id>/reactivate",
        methods=["POST"]
    )
    @roles_required("owner")
    def reactivate_restaurant_chef(restaurant_id, assignment_id):

        restaurant = get_owner_restaurant(restaurant_id)
        assignment = (
            ChefAssignment.query
            .filter_by(
                id=assignment_id,
                restaurant_id=restaurant.id
            )
            .first_or_404()
        )

        assignment.status = "APPROVED"
        assignment.approved_at = assignment.approved_at or utc_now()
        assignment.user.active = True
        db.session.commit()

        flash(f"Chef {assignment.user.full_name} is active again.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#chefs")


    @app.route("/owner/restaurant/<int:restaurant_id>/chef/<int:assignment_id>/unapprove", methods=["POST"])
    @roles_required("owner")
    def unapprove_restaurant_chef(restaurant_id, assignment_id):
        restaurant = get_owner_restaurant(restaurant_id)
        assignment = ChefAssignment.query.filter_by(id=assignment_id, restaurant_id=restaurant.id).first_or_404()
        assignment.status = "SUSPENDED"
        assignment.user.active = False
        db.session.commit()
        flash(f"Chef {assignment.user.full_name} has been unapproved and kitchen access is disabled.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#chefs")


    # =================================================
    # DELIVERY PARTNER COMMAND CENTER
    # =================================================

    @app.route("/delivery-partner/command-center")
    @roles_required("delivery_partner")
    def delivery_partner_dashboard():
        assignment = get_current_delivery_partner_assignment()
        restaurant = assignment.restaurant

        delivery_orders = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.order_type == "TAKEAWAY",
                Reservation.takeaway_method == "RESTAURANT_DELIVERY",
                Reservation.state.in_(["CONFIRMED", "CHECKED_IN", "COMPLETED"]),
                Order.state.in_(["PACKED", "SERVED", "COMPLETED"]),
                or_(
                    Reservation.delivery_partner_user_id.is_(None),
                    Reservation.delivery_partner_user_id == current_user.id
                )
            )
            .order_by(Order.created_at.asc())
            .all()
        )

        return render_template(
            "delivery_partner_dashboard.html",
            partner=current_user,
            assignment=assignment,
            restaurant=restaurant,
            orders=delivery_orders
        )


    @app.route("/delivery-partner/order/<int:order_id>/claim", methods=["POST"])
    @roles_required("delivery_partner")
    def delivery_partner_claim_order(order_id):
        assignment = get_current_delivery_partner_assignment()
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Order.id == order_id,
                Reservation.restaurant_id == assignment.restaurant_id,
                Reservation.order_type == "TAKEAWAY",
                Reservation.takeaway_method == "RESTAURANT_DELIVERY",
                Reservation.fulfillment_status == "READY_FOR_DELIVERY",
                Order.state == "PACKED"
            )
            .first_or_404()
        )

        if order.reservation.delivery_partner_user_id not in {None, current_user.id}:
            flash("This delivery order is already assigned to another delivery partner.")
            return redirect(url_for("delivery_partner_dashboard"))

        order.reservation.delivery_partner_user_id = current_user.id
        order.reservation.fulfillment_status = "OUT_FOR_DELIVERY"
        db.session.add(
            OrderStatusHistory(
                order_id=order.id,
                from_state=order.state,
                to_state=order.state,
                changed_by_user_id=current_user.id,
                changed_by_role=current_user.role,
                action="DELIVERY_PARTNER_ASSIGNED",
                changed_at=utc_now(),
                note=f"Delivery partner {current_user.full_name} accepted the restaurant delivery."
            )
        )
        create_notification(
            order.reservation.customer_id,
            "Delivery partner assigned",
            f"{current_user.full_name} is the SmartServer delivery partner for order {order.reservation.reservation_code}.",
            category="ORDER_FULFILLMENT"
        )
        db.session.commit()
        flash("Delivery order assigned to you. Verify the customer's SmartServer OTP only at physical handover.")
        return redirect(url_for("delivery_partner_dashboard"))


    @app.route("/delivery-partner/order/<int:order_id>/handoff-verify", methods=["POST"])
    @roles_required("delivery_partner")
    def delivery_partner_verify_handoff(order_id):
        assignment = get_current_delivery_partner_assignment()
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Order.id == order_id,
                Reservation.restaurant_id == assignment.restaurant_id,
                Reservation.order_type == "TAKEAWAY",
                Reservation.takeaway_method == "RESTAURANT_DELIVERY",
                Reservation.delivery_partner_user_id == current_user.id
            )
            .first_or_404()
        )
        reservation = order.reservation

        if order.state != "PACKED":
            flash("The packed order must be ready before delivery handoff verification.")
            return redirect(url_for("delivery_partner_dashboard"))

        otp = request.form.get("otp", "").strip()
        if not re.fullmatch(r"\d{6}", otp):
            flash("Enter the customer's 6-digit SmartServer OTP.")
            return redirect(url_for("delivery_partner_dashboard"))

        if not reservation.fulfillment_otp_hash or not hmac.compare_digest(
            reservation.fulfillment_otp_hash,
            hash_fulfillment_otp(otp)
        ):
            flash("OTP verification failed. Do not hand over the order until the customer's OTP is correct.")
            return redirect(url_for("delivery_partner_dashboard"))

        if reservation.handoff_verified_at is not None:
            flash("This order has already passed customer handoff verification.")
            return redirect(url_for("delivery_partner_dashboard"))

        reservation.handoff_verified_at = utc_now()
        reservation.fulfillment_status = "HANDED_TO_CUSTOMER"

        for reservation_order in reservation.orders:
            if reservation_order.state not in {"CANCELLED", "SERVED"}:
                previous_state = reservation_order.state
                reservation_order.state = "SERVED"
                db.session.add(
                    OrderStatusHistory(
                        order_id=reservation_order.id,
                        from_state=previous_state,
                        to_state="SERVED",
                        changed_by_user_id=current_user.id,
                        changed_by_role=current_user.role,
                        action="DELIVERY_HANDOFF_OTP_VERIFIED",
                        changed_at=utc_now(),
                        note="Customer SmartServer OTP verified by the approved restaurant delivery partner."
                    )
                )

        create_notification(
            reservation.customer_id,
            "Delivery handoff verified",
            f"Your delivery partner {current_user.full_name} verified your SmartServer OTP. Please confirm receipt after you physically receive the food.",
            category="ORDER_FULFILLMENT"
        )
        db.session.commit()
        flash("Customer OTP verified successfully. You may hand over the packed food now.")
        return redirect(url_for("delivery_partner_dashboard"))


    # =================================================
    # CHEF COMMAND CENTER
    # =================================================

    def get_current_chef_assignment():

        assignment = (
            ChefAssignment.query
            .filter_by(
                user_id=current_user.id,
                status="APPROVED"
            )
            .join(Restaurant, ChefAssignment.restaurant_id == Restaurant.id)
            .filter(
                Restaurant.active.is_(True),
                Restaurant.approved.is_(True)
            )
            .order_by(ChefAssignment.approved_at.desc())
            .first()
        )

        if assignment is None:
            abort(403)

        return assignment


    @app.route("/chef/command-center")
    @roles_required("chef")
    def chef_dashboard():

        process_expired_reservations()

        assignment = get_current_chef_assignment()
        restaurant = assignment.restaurant

        active_states = ["PENDING", "CONFIRMED", "PREPARING", "PACKED"]

        orders = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .join(MenuItem, Order.menu_item_id == MenuItem.id)
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Reservation.state.in_(["CONFIRMED", "CHECKED_IN"]),
                Order.state.in_(active_states)
            )
            .order_by(Order.created_at.asc())
            .all()
        )

        # Give the chef the exact reservation schedule and assigned table, rather
        # than the order creation timestamp or a legacy table_number field.
        local_tz = timezone(timedelta(hours=5, minutes=30))
        for kitchen_order in orders:
            reservation = kitchen_order.reservation
            scheduled = getattr(reservation, "booking_time", None) if reservation else None
            if scheduled is not None:
                if scheduled.tzinfo is None:
                    scheduled = scheduled.replace(tzinfo=timezone.utc)
                kitchen_order.chef_scheduled_time = scheduled.astimezone(local_tz)
            else:
                kitchen_order.chef_scheduled_time = getattr(kitchen_order, "created_at", None)
            linked_table = getattr(reservation, "table", None) if reservation else None
            kitchen_order.chef_table_label = (
                getattr(linked_table, "table_name", None)
                or (f"Table #{reservation.table_id}" if reservation and getattr(reservation, "table_id", None) else None)
                or getattr(kitchen_order, "table_number", None)
                or "Not assigned"
            )

        pending_orders = sum(1 for order in orders if order.state in {"PENDING", "CONFIRMED"})
        preparing_orders = sum(1 for order in orders if order.state == "PREPARING")
        ready_orders = sum(1 for order in orders if order.state == "PACKED")

        local_today = utc_now().astimezone(local_tz).date()
        day_start = datetime.combine(local_today, datetime.min.time(), tzinfo=local_tz).astimezone(timezone.utc)
        day_end = day_start + timedelta(days=1)

        # Count completed orders from the actual SERVED/COMPLETED event first.
        # Fall back to older timestamps when historical status rows are missing.
        completed_order_ids_today = set()

        served_orders = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Order.state.in_(["SERVED", "COMPLETED"])
            )
            .all()
        )

        for served_order in served_orders:
            completion_timestamp = None

            served_history = (
                OrderStatusHistory.query
                .filter(
                    OrderStatusHistory.order_id == served_order.id,
                    OrderStatusHistory.to_state.in_(["SERVED", "COMPLETED"])
                )
                .order_by(OrderStatusHistory.changed_at.desc())
                .first()
            )

            if served_history is not None:
                completion_timestamp = served_history.changed_at

            if completion_timestamp is None:
                completion_timestamp = getattr(served_order, "packed_at", None)

            if completion_timestamp is None:
                completion_timestamp = getattr(served_order, "handled_at", None)

            if completion_timestamp is None:
                completion_timestamp = getattr(served_order, "created_at", None)

            if completion_timestamp is None:
                continue

            if completion_timestamp.tzinfo is None:
                completion_timestamp = completion_timestamp.replace(tzinfo=timezone.utc)
            else:
                completion_timestamp = completion_timestamp.astimezone(timezone.utc)

            if day_start <= completion_timestamp < day_end:
                completed_order_ids_today.add(served_order.id)

        completed_today = len(completed_order_ids_today)

        total_today = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Order.created_at >= day_start,
                Order.created_at < day_end
            )
            .count()
        )

        return render_template(
            "chef_dashboard.html",
            restaurant=restaurant,
            chef=current_user,
            assignment=assignment,
            orders=orders,
            active_orders=len(orders),
            pending_orders=pending_orders,
            preparing_orders=preparing_orders,
            ready_orders=ready_orders,
            completed_orders=completed_today,
            total_today=total_today
        )


    @app.route(
        "/chef/order/<int:order_id>/claim",
        methods=["POST"]
    )
    @roles_required("chef")
    def chef_claim_order(order_id):
        assignment = get_current_chef_assignment()

        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(
                Order.id == order_id,
                Reservation.restaurant_id == assignment.restaurant_id,
                Reservation.state.in_(["CONFIRMED", "CHECKED_IN"]),
                Order.state.in_(["PENDING", "CONFIRMED", "PREPARING", "PACKED"])
            )
            .first()
        )

        if order is None:
            flash("This order is no longer available for claiming.")
            return redirect(url_for("chef_dashboard"))

        # Use a SQLAlchemy Core UPDATE against the Order table. This avoids
        # Query.update() restrictions when joined queries are involved and
        # keeps claiming atomic so two chefs cannot claim the same order.
        result = db.session.execute(
            Order.__table__.update()
            .where(
                Order.__table__.c.id == order_id,
                Order.__table__.c.handled_by_chef_id.is_(None)
            )
            .values(
                handled_by_chef_id=current_user.id,
                handled_at=utc_now()
            )
        )

        if result.rowcount != 1:
            db.session.rollback()
            flash("This order is already being handled by another chef.")
            return redirect(url_for("chef_dashboard"))

        db.session.add(
            OrderStatusHistory(
                order_id=order.id,
                from_state=order.state,
                to_state=order.state,
                changed_by_user_id=current_user.id,
                changed_by_role=current_user.role,
                action="CLAIMED",
                changed_at=utc_now(),
                note=f"Order claimed by chef {current_user.full_name}."
            )
        )

        db.session.commit()
        flash("Order assigned to you. Other chefs cannot take this order now.")
        return redirect(url_for("chef_dashboard"))


    @app.route(
        "/chef/order/<int:order_id>/status",
        methods=["POST"]
    )
    @roles_required("chef")
    def chef_update_order_status(order_id):
        assignment = get_current_chef_assignment()
        order = (
            Order.query
            .join(Reservation, Order.reservation_id == Reservation.id)
            .filter(Order.id == order_id, Reservation.restaurant_id == assignment.restaurant_id)
            .first_or_404()
        )
        if order.handled_by_chef_id is not None and order.handled_by_chef_id != current_user.id:
            flash("This order is already being handled by another chef.")
            return redirect(url_for("chef_dashboard"))
        if order.handled_by_chef_id is None:
            order.handled_by_chef_id = current_user.id
            order.handled_at = utc_now()
        new_state = request.form.get("state", request.form.get("status", "")).strip().upper()

        if new_state == "SERVED" and order.reservation.order_type == "TAKEAWAY":
            if order.state != "PACKED":
                flash("The packed order must be ready before handoff verification.")
                return redirect(url_for("chef_dashboard"))
            flash("Enter the customer's SmartServer OTP to verify the exact customer before handoff.")
            return redirect(url_for("chef_dashboard") + f"#order-{order.id}")

        allowed_transitions = {
            "PENDING": {"PREPARING", "CANCELLED"},
            "CONFIRMED": {"PREPARING", "CANCELLED"},
            "PREPARING": {"READY"},
            "READY": {"PACKED"},
            "PACKED": {"SERVED"},
        }
        if new_state not in allowed_transitions.get(order.state, set()):
            flash(f"Invalid kitchen transition: {order.state} → {new_state}.")
            return redirect(url_for("chef_dashboard"))
        previous_state = order.state
        order.state = new_state
        if new_state == "PACKED":
            order.packed_at = utc_now()

        db.session.add(
            OrderStatusHistory(
                order_id=order.id,
                from_state=previous_state,
                to_state=new_state,
                changed_by_user_id=current_user.id,
                changed_by_role=current_user.role,
                action="STATUS_CHANGED",
                changed_at=utc_now(),
                note=f"Chef {current_user.full_name} changed order status from {previous_state} to {new_state}."
            )
        )

        db.session.commit()
        messages = {
            "PREPARING": f"{order.menu_item.name} is now being prepared.",
            "READY": f"{order.menu_item.name} is ready.",
            "PACKED": f"{order.menu_item.name} has been packed and is ready for pickup/serving.",
            "SERVED": f"{order.menu_item.name} marked as served.",
            "CANCELLED": f"{order.menu_item.name} order item cancelled."
        }
        flash(messages.get(new_state, "Order status updated."))
        return redirect(url_for("chef_dashboard"))

    # =================================================
    # DONATION RE-OFFER / REMOVE
    # =================================================

    @app.route(
        "/owner/donation/<int:donation_id>/reoffer",
        methods=["POST"]
    )
    @roles_required("owner")
    def reoffer_donation(donation_id):
        donation = (
            Donation.query
            .join(Restaurant, Donation.restaurant_id == Restaurant.id)
            .filter(
                Donation.id == donation_id,
                Restaurant.owner_id == current_user.id
            )
            .first_or_404()
        )

        if donation.status not in {"EXPIRED", "MISSED", "CANCELLED"}:
            flash("Only an expired, missed or removed donation can be offered again.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))

        start_text = request.form.get("collection_start_at", "").strip()
        end_text = request.form.get("collection_end_at", "").strip()
        try:
            start_at = datetime.fromisoformat(start_text)
            end_at = datetime.fromisoformat(end_text)
            if start_at.tzinfo is None:
                start_at = start_at.replace(tzinfo=BUSINESS_TIMEZONE)
            if end_at.tzinfo is None:
                end_at = end_at.replace(tzinfo=BUSINESS_TIMEZONE)
            start_at = start_at.astimezone(timezone.utc)
            end_at = end_at.astimezone(timezone.utc)
        except ValueError:
            flash("Enter a valid new donation collection time slot.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))

        if end_at <= start_at or end_at <= utc_now():
            flash("The new donation collection end time must be after the start time and in the future.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))

        donation.status = "AVAILABLE"
        donation.organization_id = None
        donation.claimed_at = None
        donation.collected_at = None
        donation.no_show_at = None
        donation.expired_at = None
        donation.collection_start_at = start_at
        donation.collection_end_at = end_at
        donation.reoffer_count = (donation.reoffer_count or 0) + 1
        db.session.commit()
        flash("Donation re-offered successfully for the new collection time slot.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))


    @app.route(
        "/owner/donation/<int:donation_id>/remove",
        methods=["POST"]
    )
    @roles_required("owner")
    def remove_donation(donation_id):
        donation = (
            Donation.query
            .join(Restaurant, Donation.restaurant_id == Restaurant.id)
            .filter(
                Donation.id == donation_id,
                Restaurant.owner_id == current_user.id
            )
            .first_or_404()
        )

        if donation.status == "COLLECTED":
            flash("A collected donation cannot be removed from history.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))

        history = DonationRemovalHistory(
            donation_id=donation.id,
            restaurant_id=donation.restaurant_id,
            removed_by_user_id=current_user.id,
            reason="OWNER_REMOVED_DONATION",
            collection_start_at=donation.collection_start_at,
            collection_end_at=donation.collection_end_at,
            removed_at=utc_now()
        )
        db.session.add(history)
        if donation.organization is not None and donation.organization.user_id:
            create_notification(
                donation.organization.user_id,
                "Donation removed by restaurant",
                (
                    f'The restaurant removed the donation "{donation.description}". '
                    "This donation is no longer available for collection."
                ),
                category="DONATION_UPDATE"
            )
        donation.status = "CANCELLED"
        donation.expired_at = utc_now()
        donation.organization_id = None
        donation.claimed_at = None
        db.session.commit()
        flash("Donation removed and recorded in the donation removal history.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=donation.restaurant_id))


    # =================================================
    # OWNER DONATIONS
    # =================================================

    @app.route(
        "/owner/donations"
    )
    @roles_required(
        "owner"
    )
    def owner_donations():

        process_expired_donations()

        restaurants = (

            Restaurant.query

            .filter_by(
                owner_id=current_user.id
            )

            .all()

        )


        restaurant_ids = [

            restaurant.id

            for restaurant in restaurants

        ]


        if restaurant_ids:

            donations = (

                Donation.query

                .filter(

                    Donation.restaurant_id.in_(
                        restaurant_ids
                    )

                )

                .order_by(
                    Donation.created_at.desc()
                )

                .all()

            )

        else:

            donations = []


        approved_organizations = (

            Organization.query

            .filter_by(
                approved=True
            )

            .order_by(
                Organization.name.asc()
            )

            .all()

        )


        return render_template(

            "owner_donations.html",

            restaurants=restaurants,

            donations=donations,

            approved_organizations=(
                approved_organizations
            )

        )


    # =================================================
    # MARK DONATION COLLECTED
    # =================================================

    @app.route(
        "/owner/donation/<int:donation_id>/collect",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def mark_donation_collected(
        donation_id
    ):

        donation = (

            Donation.query

            .join(
                Restaurant
            )

            .filter(

                Donation.id
                == donation_id,

                Restaurant.owner_id
                == current_user.id

            )

            .first_or_404()

        )


        if donation.status != "CLAIMED":

            flash(
                "Only claimed donations can be marked collected."
            )

            return redirect(
                url_for(
                    "owner_donations"
                )
            )


        donation.status = "COLLECTED"

        donation.collected_at = utc_now()

        db.session.commit()


        flash(
            "Donation marked as collected."
        )


        return redirect(
            url_for(
                "owner_donations"
            )
        )


    # =================================================
    # =================================================
    # MARK NGO DONATION AS NOT COLLECTED
    # =================================================

    @app.route(
        "/owner/donation/<int:donation_id>/missed",
        methods=["POST"]
    )
    @roles_required("owner")
    def mark_donation_missed(donation_id):
        donation = (
            Donation.query
            .join(Restaurant, Donation.restaurant_id == Restaurant.id)
            .filter(
                Donation.id == donation_id,
                Restaurant.owner_id == current_user.id
            )
            .first_or_404()
        )

        if donation.status != "CLAIMED" or donation.organization_id is None:
            flash("Only a claimed donation can be marked as not collected.")
            return redirect(url_for("owner_donations"))

        organization_id = donation.organization_id
        updated = (
            Donation.query
            .filter(
                Donation.id == donation_id,
                Donation.status == "CLAIMED",
                Donation.organization_id == organization_id
            )
            .update(
                {
                    Donation.status: "MISSED",
                    Donation.no_show_at: utc_now()
                },
                synchronize_session=False
            )
        )

        if updated != 1:
            db.session.rollback()
            flash("This donation's collection status has already changed.")
            return redirect(url_for("owner_donations"))

        organization = db.session.get(Organization, organization_id)
        if organization is not None:
            organization.ngo_penalty_due = money(
                (organization.ngo_penalty_due or Decimal("0.00"))
                + Decimal("50.00")
            )
            # The payable amount changed, so any previously created gateway
            # order is stale and must not be reused.
            organization.ngo_penalty_order_id = None

        db.session.add(
            DonationRemovalHistory(
                donation_id=donation.id,
                restaurant_id=donation.restaurant_id,
                removed_by_user_id=current_user.id,
                reason="OWNER_MARKED_CLAIMED_DONATION_NOT_COLLECTED",
                collection_start_at=donation.collection_start_at,
                collection_end_at=donation.collection_end_at,
                removed_at=utc_now()
            )
        )

        db.session.commit()
        flash("Donation marked not collected. A ₹50 penalty is due before this NGO can claim another donation.")
        return redirect(url_for("owner_donations"))


    # =================================================
    # NGO DASHBOARD
    # =================================================

    @app.route(
        "/ngo/dashboard"
    )
    @roles_required(
        "ngo"
    )
    def ngo_dashboard():

        # Refresh reservation/no-show state before showing
        # rescue opportunities. This makes newly created
        # donations visible to the NGO without requiring an
        # admin or owner to visit another dashboard first.
        process_expired_reservations()


        organization = (

            Organization.query

            .filter_by(
                user_id=current_user.id
            )

            .first()

        )


        available_donations = (

            Donation.query

            .filter_by(
                status="AVAILABLE"
            )

            .order_by(
                Donation.created_at.desc()
            )

            .all()

        )


        claimed_donations = []


        if organization:

            claimed_donations = (

                Donation.query

                .filter_by(
                    organization_id=organization.id
                )

                .order_by(
                    Donation.created_at.desc()
                )

                .all()

            )


        return render_template(

            "ngo_dashboard.html",

            organization=organization,

            donations=available_donations,

            claimed_donations=claimed_donations,

            ngo_penalty_due=(
                money(organization.ngo_penalty_due or Decimal("0.00"))
                if organization else Decimal("0.00")
            )

        )


    # =================================================
    # CREATE ORGANIZATION
    # =================================================

    @app.route(
        "/ngo/profile/create",
        methods=[
            "GET",
            "POST"
        ]
    )
    @roles_required(
        "ngo"
    )
    def create_organization():

        existing = (

            Organization.query

            .filter_by(
                user_id=current_user.id
            )

            .first()

        )


        if existing:

            return redirect(
                url_for(
                    "ngo_dashboard"
                )
            )


        if request.method == "POST":

            name = request.form.get(
                "name",
                ""
            ).strip()


            city = request.form.get(
                "city",
                ""
            ).strip()


            address = request.form.get(
                "address",
                ""
            ).strip()


            contact_person = request.form.get(
                "contact_person",
                ""
            ).strip()


            phone = request.form.get(
                "phone",
                ""
            ).strip()


            if (

                not name

                or not city

                or not address

                or not contact_person

                or not phone

            ):

                flash(
                    "Please fill all required organization details."
                )

                return redirect(
                    url_for(
                        "create_organization"
                    )
                )


            organization = Organization(

                user_id=current_user.id,

                name=name,

                city=city,

                address=address,

                description=request.form.get(
                    "description",
                    ""
                ).strip(),

                phone=phone,

                contact_person=contact_person,

                approved=False

            )


            try:

                db.session.add(
                    organization
                )

                db.session.commit()


            except Exception:

                db.session.rollback()

                flash(
                    "Unable to create organization profile."
                )

                return redirect(
                    url_for(
                        "create_organization"
                    )
                )


            flash(
                "Organization submitted for platform approval."
            )


            return redirect(
                url_for(
                    "ngo_dashboard"
                )
            )


        return render_template(
            "create_organization.html"
        )


    # =================================================
    # NGO ₹50 MISSED-COLLECTION PENALTY PAYMENT
    # =================================================

    @app.route("/ngo/penalty/pay")
    @roles_required("ngo")
    def ngo_penalty_payment():
        organization = Organization.query.filter_by(
            user_id=current_user.id,
            approved=True
        ).first()

        if organization is None:
            flash("Your organization must be approved first.")
            return redirect(url_for("ngo_dashboard"))

        amount_due = money(organization.ngo_penalty_due or Decimal("0.00"))
        if amount_due <= Decimal("0.00"):
            flash("Your organization has no pending collection penalty.")
            return redirect(url_for("ngo_dashboard"))

        provider = str(app.config.get("PAYMENT_PROVIDER", "DEMO")).strip().upper()
        gateway_order_id = None
        error_message = None

        if provider == "RAZORPAY":
            try:
                validate_razorpay_configuration()
                client = get_razorpay_client()
                if not organization.ngo_penalty_order_id:
                    gateway_order = client.order.create(data={
                        "amount": int(amount_due * Decimal("100")),
                        "currency": "INR",
                        "receipt": "NGO-" + uuid.uuid4().hex[:20].upper(),
                        "partial_payment": False,
                        "notes": {
                            "smartserver_organization_id": str(organization.id),
                            "purpose": "NGO missed donation collection penalty"
                        }
                    })
                    organization.ngo_penalty_order_id = gateway_order.get("id")
                    db.session.commit()
                gateway_order_id = organization.ngo_penalty_order_id
            except Exception:
                db.session.rollback()
                error_message = "Unable to create the Razorpay payment. Check your Razorpay Test Mode credentials and try again."
        elif provider != "DEMO":
            error_message = "This configured payment provider is not connected to the NGO penalty flow. Set PAYMENT_PROVIDER=RAZORPAY or DEMO."

        return render_template_string(
            """
            <!doctype html>
            <html lang="en"><head><meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <title>NGO Collection Penalty</title>
            <style>
            body{font-family:Arial,sans-serif;background:#f4f7fb;margin:0;padding:24px;color:#172033}
            main{max-width:520px;margin:8vh auto;background:white;padding:28px;border-radius:16px;box-shadow:0 8px 30px #17203318}
            h1{margin-top:0;font-size:24px}.amount{font-size:32px;font-weight:700;margin:20px 0}
            button,a{display:inline-block;border:0;border-radius:8px;padding:12px 18px;font-weight:700;text-decoration:none;cursor:pointer}
            button{background:#155eef;color:white}a{background:#edf2f8;color:#172033;margin-left:8px}
            .error{color:#b42318;background:#fff1f0;padding:12px;border-radius:8px}
            .note{color:#667085;font-size:14px;line-height:1.5}
            </style></head><body><main>
            <h1>Donation Collection Penalty</h1>
            <p>Your organization previously claimed a donation that was marked as not collected by the restaurant owner.</p>
            <div class="amount">₹{{ amount_due }}</div>
            {% if error_message %}
              <p class="error">{{ error_message }}</p>
              <a href="{{ dashboard_url }}">Back to dashboard</a>
            {% elif provider == "RAZORPAY" and gateway_order_id %}
              <p>Complete this payment to unlock donation claims.</p>
              <button id="pay-button" type="button">Pay ₹{{ amount_due }}</button>
              <p class="note">Payment is confirmed only after server-side signature and captured-payment verification.</p>
              <script src="https://checkout.razorpay.com/v1/checkout.js"></script>
              <script>
              document.getElementById("pay-button").onclick = function () {
                var options = {
                  key: {{ key_id|tojson }},
                  amount: {{ amount_paise }},
                  currency: "INR",
                  name: "SmartServer",
                  description: "NGO missed collection penalty",
                  order_id: {{ gateway_order_id|tojson }},
                  handler: function (response) {
                    fetch({{ verify_url|tojson }}, {
                      method: "POST",
                      headers: {"Content-Type": "application/json"},
                      body: JSON.stringify(response)
                    }).then(function (r) { return r.json(); })
                      .then(function (data) {
                        if (data.ok) { window.location.href = data.redirect_url; }
                        else { alert(data.message || "Payment verification failed."); }
                      }).catch(function () { alert("Could not verify payment. Please try again."); });
                  }
                };
                new Razorpay(options).open();
              };
              </script>
            {% elif provider == "DEMO" %}
              <p class="note">DEMO mode simulates payment only; it does not transfer real money. Configure Razorpay for real payment processing.</p>
              <form method="post" action="{{ verify_url }}">
                <input type="hidden" name="demo_confirm" value="1">
                <button type="submit">Simulate ₹{{ amount_due }} payment (DEMO)</button>
                <a href="{{ dashboard_url }}">Cancel</a>
              </form>
            {% else %}
              <p class="error">Payment provider configuration is not supported for this penalty.</p>
            {% endif %}
            </main></body></html>
            """,
            amount_due=f"{amount_due:.2f}",
            amount_paise=int(amount_due * Decimal("100")),
            provider=provider,
            gateway_order_id=gateway_order_id,
            key_id=app.config.get("RAZORPAY_KEY_ID", ""),
            error_message=error_message,
            verify_url=url_for("verify_ngo_penalty_payment"),
            dashboard_url=url_for("ngo_dashboard")
        )


    @app.route("/ngo/penalty/verify", methods=["POST"])
    @roles_required("ngo")
    def verify_ngo_penalty_payment():
        organization = Organization.query.filter_by(
            user_id=current_user.id,
            approved=True
        ).first_or_404()

        amount_due = money(organization.ngo_penalty_due or Decimal("0.00"))
        if amount_due <= Decimal("0.00"):
            return {"ok": True, "redirect_url": url_for("ngo_dashboard")}

        provider = str(app.config.get("PAYMENT_PROVIDER", "DEMO")).strip().upper()

        if provider == "DEMO":
            if request.form.get("demo_confirm") != "1":
                return {"ok": False, "message": "Use the explicit DEMO payment button."}, 400
            organization.ngo_penalty_due = Decimal("0.00")
            organization.ngo_penalty_order_id = None
            db.session.commit()
            flash("DEMO payment recorded. No real money was transferred.")
            return redirect(url_for("ngo_dashboard"))

        if provider != "RAZORPAY":
            return {"ok": False, "message": "This payment provider is not supported for this penalty."}, 400

        data = request.get_json(silent=True) or {}
        payment_id = str(data.get("razorpay_payment_id", "")).strip()
        order_id = str(data.get("razorpay_order_id", "")).strip()
        signature = str(data.get("razorpay_signature", "")).strip()
        secret = str(app.config.get("RAZORPAY_KEY_SECRET", "") or "").strip()

        if not payment_id or not order_id or not signature or not secret:
            return {"ok": False, "message": "Missing payment verification details."}, 400
        if order_id != organization.ngo_penalty_order_id:
            return {"ok": False, "message": "Payment order does not match this NGO penalty."}, 400

        expected_signature = hmac.new(
            secret.encode("utf-8"),
            f"{order_id}|{payment_id}".encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_signature, signature):
            return {"ok": False, "message": "Payment signature verification failed."}, 400

        try:
            client = get_razorpay_client()
            gateway_payment = client.payment.fetch(payment_id)
            if (
                gateway_payment.get("order_id") != order_id
                or int(gateway_payment.get("amount", 0)) != int(amount_due * Decimal("100"))
                or str(gateway_payment.get("currency", "INR")).upper() != "INR"
                or str(gateway_payment.get("status", "")).lower() != "captured"
            ):
                return {"ok": False, "message": "The penalty payment was not captured for the correct amount."}, 400
        except Exception:
            return {"ok": False, "message": "Unable to verify captured payment with Razorpay. Please retry."}, 400

        organization.ngo_penalty_due = Decimal("0.00")
        organization.ngo_penalty_order_id = None
        organization.ngo_penalty_payment_id = payment_id
        db.session.commit()
        return {"ok": True, "redirect_url": url_for("ngo_dashboard")}


    # =================================================
    # CLAIM DONATION
    # =================================================

    @app.route(
        "/ngo/donation/<int:donation_id>/claim",
        methods=["POST"]
    )
    @roles_required(
        "ngo"
    )
    def claim_donation(
        donation_id
    ):

        organization = (

            Organization.query

            .filter_by(

                user_id=current_user.id,

                approved=True

            )

            .first()

        )


        if organization is None:

            flash(
                "Your organization must be approved first."
            )

            return redirect(
                url_for(
                    "ngo_dashboard"
                )
            )

        if money(organization.ngo_penalty_due or Decimal("0.00")) > Decimal("0.00"):
            flash("Pay your pending ₹50 missed-collection penalty before claiming another donation.")
            return redirect(url_for("ngo_penalty_payment"))


        process_expired_donations()

        donation = Donation.query.filter_by(id=donation_id).first()

        if donation is None:
            flash("This donation no longer exists.")
            return redirect(url_for("ngo_dashboard"))

        now = utc_now()
        if donation.collection_start_at is not None and now < donation.collection_start_at:
            local_start = donation.collection_start_at.astimezone(BUSINESS_TIMEZONE)
            flash(
                "This donation can be claimed from "
                + local_start.strftime("%d %b %Y, %I:%M %p")
                + " IST."
            )
            return redirect(url_for("ngo_dashboard"))

        if donation.collection_end_at is not None and now >= donation.collection_end_at:
            process_expired_donations()
            flash("This donation collection slot has ended.")
            return redirect(url_for("ngo_dashboard"))

        if donation.status != "AVAILABLE":
            flash("This donation has already been claimed by another organization.")
            return redirect(url_for("ngo_dashboard"))

        try:
            updated = (
                Donation.query
                .filter(Donation.id == donation_id, Donation.status == "AVAILABLE")
                .update(
                    {
                        Donation.organization_id: organization.id,
                        Donation.status: "CLAIMED",
                        Donation.claimed_at: utc_now()
                    },
                    synchronize_session=False
                )
            )
            if updated != 1:
                db.session.rollback()
                flash("This donation was just claimed by another organization.")
                return redirect(url_for("ngo_dashboard"))
            db.session.commit()
        except Exception:
            db.session.rollback()
            flash("Unable to claim donation. Please try again.")
            return redirect(url_for("ngo_dashboard"))

        flash(
            "Donation claimed successfully."
        )


        return redirect(
            url_for(
                "ngo_dashboard"
            )
        )


    # =================================================
    # ADMIN DASHBOARD
    # =================================================

    @app.route(
        "/platform-admin/dashboard"
    )
    @roles_required(
        "admin"
    )
    def admin_dashboard():

        process_expired_reservations()


        pending_restaurants = (
            Restaurant.query
            .filter(
                Restaurant.active.is_(True),
                or_(
                    Restaurant.approved.is_(False),
                    (Restaurant.approved.is_(True)) & (Restaurant.map_verification_status == "PENDING")
                )
            )
            .order_by(Restaurant.created_at.desc())
            .all()
        )


        approved_restaurants = (

            Restaurant.query

            .filter_by(

                approved=True,

                active=True

            )

            .order_by(
                Restaurant.created_at.desc()
            )

            .all()

        )


        deactivated_restaurants = (

            Restaurant.query

            .filter_by(
                active=False
            )

            .order_by(
                Restaurant.created_at.desc()
            )

            .all()

        )


        pending_organizations = (

            Organization.query

            .filter_by(
                approved=False
            )

            .order_by(
                Organization.created_at.desc()
            )

            .all()

        )


        # NGO USER ACCOUNT APPROVAL
        # An NGO account is created inactive and cannot login until
        # a platform administrator explicitly approves it.
        pending_ngo_users = (

            User.query

            .filter_by(
                role="ngo",
                active=False
            )

            .order_by(
                User.id.desc()
            )

            .all()

        )


        approved_ngo_users = (

            User.query

            .filter_by(
                role="ngo",
                active=True
            )

            .order_by(
                User.id.desc()
            )

            .all()

        )


        approved_organizations = (

            Organization.query

            .filter_by(
                approved=True
            )

            .order_by(
                Organization.created_at.desc()
            )

            .all()

        )


        # =============================================
        # NORMAL STATISTICS
        # =============================================

        total_users = User.query.count()


        total_restaurants = (

            Restaurant.query

            .filter_by(

                approved=True,

                active=True

            )

            .count()

        )


        total_pending_restaurants = (

            Restaurant.query

            .filter_by(

                approved=False,

                active=True

            )

            .count()

        )


        total_deactivated_restaurants = (

            Restaurant.query

            .filter_by(
                active=False
            )

            .count()

        )


        total_reservations = (
            Reservation.query.count()
        )


        total_donations = (
            Donation.query.count()
        )


        available_donations = (

            Donation.query

            .filter_by(
                status="AVAILABLE"
            )

            .count()

        )


        collected_donations = (

            Donation.query

            .filter_by(
                status="COLLECTED"
            )

            .count()

        )


        total_organizations = (
            Organization.query.count()
        )


        # =============================================
        # MARKETPLACE PAYMENT STATISTICS
        # =============================================

        total_customer_payment = (

            db.session.query(

                func.coalesce(

                    func.sum(
                        Payment.gross_amount
                    ),

                    0

                )

            )

            .filter(

                Payment.state == "PAID",

                Payment.verified.is_(True)

            )

            .scalar()

        )


        total_platform_commission = (

            db.session.query(

                func.coalesce(

                    func.sum(
                        Payment.platform_commission
                    ),

                    0

                )

            )

            .filter(

                Payment.state == "PAID",

                Payment.verified.is_(True)

            )

            .scalar()

        )


        total_restaurant_payout = (

            db.session.query(

                func.coalesce(

                    func.sum(
                        RestaurantSettlement.net_amount
                    ),

                    0

                )

            )

            .filter(

                RestaurantSettlement.status
                == "PAID"

            )

            .scalar()

        )


        pending_settlements = (

            RestaurantSettlement.query

            .filter(

                RestaurantSettlement.status.in_(

                    [

                        "PENDING",

                        "PROCESSING"

                    ]

                )

            )

            .count()

        )


        paid_payments = (

            Payment.query

            .filter(

                Payment.state == "PAID",

                Payment.verified.is_(True)

            )

            .count()

        )


        commission_payouts_received = (
            CommissionPayout.query
            .filter_by(status="PAID")
            .order_by(CommissionPayout.paid_at.desc())
            .limit(25)
            .all()
        )

        total_commission_payouts_received = (
            db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
            .filter(CommissionPayout.status == "PAID")
            .scalar()
            or Decimal("0.00")
        )

        admin_notifications = (
            Notification.query
            .filter_by(user_id=current_user.id, is_read=False)
            .order_by(Notification.created_at.desc())
            .limit(10)
            .all()
        )

        # -------------------------------------------------
        # ADMIN OWNER / CHEF / ORGANIZATION DIRECTORIES
        # -------------------------------------------------
        # These records intentionally include pending, approved, active and
        # deactivated entries so the administrator can see the complete
        # platform directory. The previous dashboard template expected these
        # collections but the route did not pass them, which made Jinja render
        # every directory as 0 records.
        restaurant_owner_records = (
            Restaurant.query
            .join(User, Restaurant.owner_id == User.id)
            .filter(User.role == "owner")
            .order_by(Restaurant.created_at.desc())
            .all()
        )

        chef_assignment_records = (
            ChefAssignment.query
            .join(User, ChefAssignment.user_id == User.id)
            .join(Restaurant, ChefAssignment.restaurant_id == Restaurant.id)
            .order_by(ChefAssignment.created_at.desc())
            .all()
        )

        delivery_partner_assignment_records = (
            DeliveryPartnerAssignment.query
            .join(User, DeliveryPartnerAssignment.user_id == User.id)
            .join(Restaurant, DeliveryPartnerAssignment.restaurant_id == Restaurant.id)
            .order_by(DeliveryPartnerAssignment.created_at.desc())
            .all()
        )

        pending_restaurant_profile_changes = (
            RestaurantProfileChange.query
            .filter_by(status="PENDING")
            .order_by(RestaurantProfileChange.created_at.desc())
            .all()
        )

        organization_records = (
            Organization.query
            .outerjoin(User, Organization.user_id == User.id)
            .order_by(Organization.created_at.desc())
            .all()
        )

        # -------------------------------------------------
        # TODAY'S COMMISSION LEDGER FOR ADMIN
        # -------------------------------------------------
        business_today = utc_now().astimezone(BUSINESS_TIMEZONE).date()
        local_start = datetime.combine(
            business_today,
            datetime.min.time(),
            tzinfo=BUSINESS_TIMEZONE
        )
        local_end = local_start + timedelta(days=1)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = local_end.astimezone(timezone.utc)

        restaurant_collaboration_records = (
            RestaurantPlatformCollaboration.query
            .join(Restaurant, RestaurantPlatformCollaboration.restaurant_id == Restaurant.id)
            .order_by(RestaurantPlatformCollaboration.updated_at.desc())
            .limit(100)
            .all()
        )

        commission_due_records = []
        commission_restaurants = (
            Restaurant.query
            .join(User, Restaurant.owner_id == User.id)
            .filter(User.role == "owner")
            .order_by(Restaurant.name.asc())
            .all()
        )

        for commission_restaurant in commission_restaurants:
            due_amount, extra_charge_due, today_total_due = daily_owner_due_total(
                commission_restaurant,
                business_today
            )
            all_time_due_amount, all_time_late_charge_due, all_time_total_due = (
                all_time_owner_commission_due(commission_restaurant)
            )

            paid_amount = (
                db.session.query(
                    func.coalesce(func.sum(CommissionPayout.amount), 0)
                )
                .filter(
                    CommissionPayout.restaurant_id == commission_restaurant.id,
                    CommissionPayout.status == "PAID"
                )
                .scalar()
                or Decimal("0.00")
            )
            paid_amount = money(paid_amount)

            remaining_amount = money(
                max(all_time_total_due - paid_amount, Decimal("0.00"))
            )

            if all_time_total_due > Decimal("0.00") or paid_amount > Decimal("0.00"):
                commission_restaurant.commission_due_today = due_amount
                commission_restaurant.commission_extra_charge_due_today = extra_charge_due
                commission_restaurant.commission_total_due_today = all_time_total_due
                commission_restaurant.commission_all_time_commission_due = all_time_due_amount
                commission_restaurant.commission_all_time_late_charge_due = all_time_late_charge_due
                commission_restaurant.commission_paid_today = paid_amount
                commission_restaurant.commission_remaining_today = remaining_amount
                commission_restaurant.commission_payment_status = (
                    "PAID" if remaining_amount <= Decimal("0.00")
                    else ("PARTIALLY PAID" if paid_amount > Decimal("0.00") else "DUE")
                )
                commission_due_records.append(commission_restaurant)

        return render_template(

            "admin_dashboard.html",

            pending_restaurants=(
                pending_restaurants
            ),

            approved_restaurants=(
                approved_restaurants
            ),

            deactivated_restaurants=(
                deactivated_restaurants
            ),

            pending_organizations=(
                pending_organizations
            ),

            approved_organizations=(
                approved_organizations
            ),

            pending_ngo_users=(
                pending_ngo_users
            ),

            approved_ngo_users=(
                approved_ngo_users
            ),

            total_pending_ngo_users=(
                len(pending_ngo_users)
            ),

            total_users=total_users,

            total_restaurants=(
                total_restaurants
            ),

            total_pending_restaurants=(
                total_pending_restaurants
            ),

            total_deactivated_restaurants=(
                total_deactivated_restaurants
            ),

            total_reservations=(
                total_reservations
            ),

            total_donations=(
                total_donations
            ),

            available_donations=(
                available_donations
            ),

            collected_donations=(
                collected_donations
            ),

            total_organizations=(
                total_organizations
            ),

            total_customer_payment=(
                total_customer_payment
            ),

            total_platform_commission=(
                total_platform_commission
            ),

            total_restaurant_payout=(
                total_restaurant_payout
            ),

            pending_settlements=(
                pending_settlements
            ),

            paid_payments=paid_payments,

            commission_payouts_received=commission_payouts_received,

            total_commission_payouts_received=money(
                total_commission_payouts_received
            ),

            admin_notifications=admin_notifications,

            restaurant_owner_records=restaurant_owner_records,

            chef_assignment_records=chef_assignment_records,

            delivery_partner_assignment_records=delivery_partner_assignment_records,

            pending_restaurant_profile_changes=pending_restaurant_profile_changes,

            organization_records=organization_records,

            commission_due_records=commission_due_records,

            commission_business_date=business_today,

            restaurant_collaboration_records=restaurant_collaboration_records

        )


    # =================================================
    # ADMIN DELIVERY PARTNER ACCESS CONTROL
    # =================================================

    @app.route("/platform-admin/delivery-partner/<int:assignment_id>/unapprove", methods=["POST"])
    @roles_required("admin")
    def admin_unapprove_delivery_partner(assignment_id):
        assignment = DeliveryPartnerAssignment.query.get_or_404(assignment_id)
        assignment.status = "SUSPENDED"

        # An unapproved partner must immediately lose the ability to take any
        # new delivery order. Existing uncompleted assignments are released so
        # the restaurant can choose another approved partner.
        db.session.execute(
            text("UPDATE reservations SET delivery_partner_user_id = NULL, fulfillment_status = CASE WHEN fulfillment_status = 'OUT_FOR_DELIVERY' THEN 'READY_FOR_DELIVERY' ELSE fulfillment_status END WHERE restaurant_id = :rid AND delivery_partner_user_id = :uid AND order_type = 'TAKEAWAY' AND fulfillment_status IN ('READY_FOR_DELIVERY','OUT_FOR_DELIVERY')"),
            {"rid": assignment.restaurant_id, "uid": assignment.user_id}
        )
        db.session.commit()
        create_notification(assignment.user.id, "Delivery partner access removed", f"SmartServer admin removed your delivery-partner approval for {assignment.restaurant.name}. You cannot take new restaurant-delivery orders.", category="DELIVERY_PARTNER")
        flash(f"Delivery partner {assignment.user.full_name} has been unapproved. No new delivery orders can be taken by this account.")
        return redirect(url_for("admin_dashboard"))


    @app.route("/platform-admin/restaurant-profile-change/<int:request_id>/approve", methods=["POST"])
    @roles_required("admin")
    def approve_restaurant_profile_change(request_id):
        change = RestaurantProfileChange.query.get_or_404(request_id)
        if change.status != "PENDING":
            flash("This profile change request has already been reviewed.", "error")
            return redirect(url_for("admin_dashboard"))
        restaurant = Restaurant.query.get_or_404(change.restaurant_id)
        restaurant.name = change.name
        restaurant.city = change.city
        restaurant.address = change.address
        restaurant.phone = change.phone
        restaurant.cuisine = change.cuisine
        restaurant.description = change.description
        restaurant.image_url = change.image_url
        change.status = "APPROVED"
        change.reviewed_at = utc_now()
        change.reviewed_by_admin_id = current_user.id
        db.session.commit()
        flash(f"Restaurant profile changes for {restaurant.name} were approved.")
        return redirect(url_for("admin_dashboard"))


    @app.route("/platform-admin/restaurant-profile-change/<int:request_id>/reject", methods=["POST"])
    @roles_required("admin")
    def reject_restaurant_profile_change(request_id):
        change = RestaurantProfileChange.query.get_or_404(request_id)
        if change.status != "PENDING":
            flash("This profile change request has already been reviewed.", "error")
            return redirect(url_for("admin_dashboard"))
        change.status = "REJECTED"
        change.admin_note = request.form.get("admin_note", "").strip()
        change.reviewed_at = utc_now()
        change.reviewed_by_admin_id = current_user.id
        db.session.commit()
        flash("Restaurant profile change request rejected.")
        return redirect(url_for("admin_dashboard"))


    # =================================================
    # ADMIN EXTRA-CHARGE COLLECTION POLICY
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/charge-policy",
        methods=["POST"]
    )
    @roles_required("admin")
    def update_restaurant_charge_policy(restaurant_id):
        restaurant = Restaurant.query.get_or_404(restaurant_id)
        enabled = request.form.get("admin_charge_collection_enabled") == "1"
        restaurant.admin_charge_collection_enabled = enabled
        db.session.commit()
        state = "enabled" if enabled else "disabled"
        flash(f"Extra customer charge collection for {restaurant.name} is now {state}.")
        return redirect(url_for("admin_dashboard"))


    # =================================================
    # ADMIN GOOGLE MAPS RESTAURANT VERIFICATION
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/map-verify",
        methods=["POST"]
    )
    @roles_required("admin")
    def verify_restaurant_location(restaurant_id):
        restaurant = Restaurant.query.get_or_404(restaurant_id)
        verification_mode = request.form.get("verification_mode", "GOOGLE").strip().upper()
        evidence_url = request.form.get("map_evidence_url", "").strip()
        note = request.form.get("map_verification_note", "").strip()
        admin_verified_restaurant_address = request.form.get("admin_verified_restaurant_address", "").strip()

        try:
            submitted_maps_url = (restaurant.owner_submitted_maps_url or "").strip()
            if not submitted_maps_url:
                raise ValueError("This restaurant has no Google Maps link saved from owner profile creation. Ask the owner to submit the profile again with a Maps link.")

            # The administrator must verify the exact same Maps link the owner submitted.
            def _normalized_maps_url(value):
                return value.strip().rstrip("/").lower() if value else ""

            if _normalized_maps_url(evidence_url) != _normalized_maps_url(submitted_maps_url):
                raise ValueError("Verification blocked: the Maps URL entered by admin does not match the URL submitted by the owner.")

            if not admin_verified_restaurant_address:
                raise ValueError("Enter the restaurant address you independently checked on the owner's submitted Google Maps link.")
            # Accept the restaurant address with or without the separately stored city.
            # Previously the city was always appended, incorrectly rejecting an admin
            # who entered the exact restaurant address field without repeating the city.
            admin_address_normalized = normalize_verification_address(admin_verified_restaurant_address)
            owner_address_candidates = {
                normalize_verification_address(restaurant.address),
                normalize_verification_address(f"{restaurant.address}, {restaurant.city}"),
            }
            owner_address_candidates.discard("")
            if admin_address_normalized not in owner_address_candidates:
                raise ValueError("Verification blocked: the address checked by admin does not match the restaurant address submitted by the owner. Enter the restaurant address, optionally including the city.")

            if verification_mode == "GOOGLE":
                candidate = google_places_verify_restaurant(restaurant)

                address_match = geocode_google_location(
                    f"{restaurant.address}, {restaurant.city}"
                )
                map_distance_km = coordinate_distance_km(
                    address_match["latitude"],
                    address_match["longitude"],
                    candidate["latitude"],
                    candidate["longitude"]
                )
                if map_distance_km > 2.0:
                    raise ValueError(
                        "Google Maps found a restaurant candidate more than 2 km from the submitted restaurant address. "
                        "Review the location and use manual verification if the address is intentionally different."
                    )

                restaurant.latitude = candidate["latitude"]
                restaurant.longitude = candidate["longitude"]
                restaurant.map_verified_place_id = candidate["place_id"]
                restaurant.map_verified_address = candidate["formatted_address"]
                restaurant.map_verification_evidence_url = candidate["maps_url"]
                restaurant.map_verification_note = (
                    note
                    or (
                        "Automatically matched with a Google Maps / Google Places result by SmartServer admin. "
                        f"Google address-to-place safety distance: {map_distance_km:.2f} km."
                    )
                )
            else:
                if not evidence_url:
                    flash("Paste the Google Maps URL used for the manual verification.")
                    return redirect(url_for("admin_dashboard"))

                # If the owner supplied a current residential/hostel address,
                # manual admin verification also requires the admin to enter the
                # address they independently checked. Normalized text must match
                # before the restaurant is considered manually verified.
                if restaurant.owner_current_address:
                    admin_owner_address = request.form.get("admin_owner_address", "").strip()
                    if not admin_owner_address:
                        flash("Enter the owner's current address exactly as checked by the admin for manual verification.")
                        return redirect(url_for("admin_dashboard"))
                    if normalize_verification_address(admin_owner_address) != normalize_verification_address(restaurant.owner_current_address):
                        flash("Owner current/hostel address does not match the address entered by the admin. Manual verification is blocked.")
                        return redirect(url_for("admin_dashboard"))
                    restaurant.owner_address_verification_status = "VERIFIED"
                    restaurant.owner_address_verified_at = utc_now()
                    restaurant.owner_address_verified_by_admin_id = current_user.id
                    restaurant.owner_address_verified_text = admin_owner_address

                coordinate_text = request.form.get("map_coordinates", "").strip()
                match = re.search(
                    r"(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)",
                    coordinate_text
                )
                if not match:
                    flash("For manual verification, enter Google Maps latitude and longitude as: latitude, longitude.")
                    return redirect(url_for("admin_dashboard"))

                latitude = Decimal(match.group(1))
                longitude = Decimal(match.group(2))
                if latitude < Decimal("-90") or latitude > Decimal("90"):
                    raise ValueError("Latitude must be between -90 and 90.")
                if longitude < Decimal("-180") or longitude > Decimal("180"):
                    raise ValueError("Longitude must be between -180 and 180.")

                restaurant.latitude = latitude
                restaurant.longitude = longitude
                restaurant.map_verified_place_id = None
                restaurant.map_verified_address = f"Manual Google Maps coordinates: {latitude}, {longitude}"
                restaurant.map_verification_evidence_url = evidence_url
                restaurant.map_verification_note = note or "Verified manually by SmartServer platform admin using Google Maps."

            restaurant.map_verification_status = "VERIFIED"
            restaurant.map_verified_at = utc_now()
            restaurant.map_verified_by_admin_id = current_user.id
            db.session.commit()
            flash(
                f"Google Maps location verified for {restaurant.name}. The restaurant can now be approved and can use restaurant delivery."
            )
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc))
        except Exception as exc:
            db.session.rollback()
            flash("Google Maps verification failed. Please check the address/API configuration or use manual verification.")

        return redirect(url_for("admin_dashboard"))


    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/map-reject",
        methods=["POST"]
    )
    @roles_required("admin")
    def reject_restaurant_location(restaurant_id):
        restaurant = Restaurant.query.get_or_404(restaurant_id)
        restaurant.map_verification_status = "REJECTED"
        restaurant.map_verification_note = request.form.get("map_verification_note", "").strip() or "Location could not be verified by SmartServer admin."
        restaurant.map_verified_at = utc_now()
        restaurant.map_verified_by_admin_id = current_user.id
        db.session.commit()
        flash(f"Online-order verification was rejected for {restaurant.name}. Existing at-restaurant/offline ordering remains available; online packed pickup/delivery stays locked until a new request is approved.")
        return redirect(url_for("admin_dashboard"))


    # =================================================
    # APPROVE RESTAURANT
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/approve",
        methods=["POST"]
    )
    @roles_required("admin")
    def approve_restaurant(restaurant_id):
        restaurant = db.session.get(Restaurant, restaurant_id)
        if restaurant is None:
            abort(404)

        # Require the currently logged-in administrator to re-enter their own
        # account password before making this final approval decision.
        admin_password = request.form.get("admin_password", "")
        if not admin_password:
            flash("Enter your admin login password to confirm this approval.", "error")
            return redirect(url_for("admin_dashboard"))
        if not current_user.password_hash or not check_password_hash(
            current_user.password_hash, admin_password
        ):
            flash("Admin password is incorrect. The restaurant was not approved.", "error")
            return redirect(url_for("admin_dashboard"))

        # Password confirmation is the only approval gate. Do not block the
        # admin's final decision because optional/legacy owner fields are blank.
        now = utc_now()
        restaurant.map_verification_status = "VERIFIED"
        restaurant.map_verified_at = now
        restaurant.map_verified_by_admin_id = current_user.id
        restaurant.map_verification_evidence_url = restaurant.owner_submitted_maps_url or None
        restaurant.map_verified_address = f"{restaurant.address or ''}, {restaurant.city or ''}".strip(", ")
        restaurant.map_verification_note = "Final approval confirmed by platform admin password."
        restaurant.owner_address_verification_status = "VERIFIED"
        restaurant.owner_address_verified_at = now
        restaurant.owner_address_verified_by_admin_id = current_user.id
        restaurant.owner_address_verified_text = restaurant.owner_current_address or ""
        restaurant.approved = True
        restaurant.active = True
        db.session.commit()

        flash(f"{restaurant.name} is approved and active.", "success")
        return redirect(url_for("admin_dashboard"))

    # =================================================
    # REJECT RESTAURANT
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/reject",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def reject_restaurant(
        restaurant_id
    ):

        restaurant = db.session.get(
            Restaurant,
            restaurant_id
        )


        if restaurant is None:

            abort(404)


        if restaurant.approved:

            flash(
                "Approved restaurants cannot be rejected. Deactivate them instead."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )


        db.session.delete(
            restaurant
        )

        db.session.commit()


        flash(
            "Pending restaurant rejected and removed."
        )


        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # DEACTIVATE RESTAURANT
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/deactivate",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def deactivate_restaurant(
        restaurant_id
    ):

        restaurant = db.session.get(
            Restaurant,
            restaurant_id
        )


        if restaurant is None:

            abort(404)


        restaurant.active = False

        db.session.commit()


        flash(
            "Restaurant has been deactivated."
        )


        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # ACTIVATE RESTAURANT
    # =================================================

    @app.route(
        "/platform-admin/restaurant/<int:restaurant_id>/activate",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def activate_restaurant(
        restaurant_id
    ):

        restaurant = db.session.get(
            Restaurant,
            restaurant_id
        )


        if restaurant is None:

            abort(404)


        if not restaurant.approved:

            flash(
                "Pending restaurants must be approved first."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )


        restaurant.active = True

        db.session.commit()


        flash(
            "Restaurant activated successfully."
        )


        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # APPROVE NGO ACCOUNT
    # =================================================

    @app.route(
        "/platform-admin/ngo/<int:user_id>/approve",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def approve_ngo(user_id):

        user = db.session.get(
            User,
            user_id
        )

        if user is None:

            abort(404)

        if user.role != "ngo":

            flash(
                "Only NGO accounts can be approved from this action."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )

        user.active = True

        db.session.commit()

        flash(
            f"NGO account for {user.full_name} approved successfully."
        )

        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # REJECT NGO ACCOUNT
    # =================================================

    @app.route(
        "/platform-admin/ngo/<int:user_id>/reject",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def reject_ngo(user_id):

        user = db.session.get(
            User,
            user_id
        )

        if user is None:

            abort(404)

        if user.role != "ngo":

            flash(
                "Only NGO accounts can be rejected from this action."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )

        if user.active:

            flash(
                "An already-approved NGO account cannot be rejected from this pending action. Deactivate it through account management instead."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )

        # A pending NGO cannot have normal dashboard activity because
        # the account is inactive. Remove the pending account so the
        # applicant can register again after correcting their details.
        pending_organizations = (
            Organization.query
            .filter_by(
                user_id=user.id
            )
            .all()
        )

        for organization in pending_organizations:

            db.session.delete(
                organization
            )

        db.session.delete(
            user
        )

        db.session.commit()

        flash(
            "Pending NGO registration rejected and removed."
        )

        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # APPROVE ORGANIZATION
    # =================================================

    @app.route(
        "/platform-admin/organization/<int:organization_id>/approve",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def approve_organization(
        organization_id
    ):

        organization = db.session.get(
            Organization,
            organization_id
        )


        if organization is None:

            abort(404)


        organization.approved = True

        db.session.commit()


        flash(
            "Organization approved successfully."
        )


        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # DEACTIVATE ORGANIZATION
    # =================================================

    @app.route(
        "/platform-admin/organization/<int:organization_id>/deactivate",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def deactivate_organization(
        organization_id
    ):

        organization = db.session.get(
            Organization,
            organization_id
        )

        if organization is None:
            abort(404)

        organization.active = False
        db.session.commit()

        flash(
            "Organization has been deactivated. Its account remains available for later reactivation."
        )

        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # ACTIVATE ORGANIZATION
    # =================================================

    @app.route(
        "/platform-admin/organization/<int:organization_id>/activate",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def activate_organization(
        organization_id
    ):

        organization = db.session.get(
            Organization,
            organization_id
        )

        if organization is None:
            abort(404)

        if not organization.approved:
            flash(
                "Pending organizations must be approved first."
            )
            return redirect(url_for("admin_dashboard"))

        organization.active = True
        db.session.commit()

        flash(
            "Organization activated successfully."
        )

        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # REJECT ORGANIZATION
    # =================================================

    @app.route(
        "/platform-admin/organization/<int:organization_id>/reject",
        methods=["POST"]
    )
    @roles_required(
        "admin"
    )
    def reject_organization(
        organization_id
    ):

        organization = db.session.get(
            Organization,
            organization_id
        )


        if organization is None:

            abort(404)


        if organization.approved:

            flash(
                "Approved organizations cannot be rejected from this action."
            )

            return redirect(
                url_for(
                    "admin_dashboard"
                )
            )


        db.session.delete(
            organization
        )

        db.session.commit()


        flash(
            "Pending organization rejected."
        )


        return redirect(
            url_for(
                "admin_dashboard"
            )
        )


    # =================================================
    # OWNER FOOD EDIT / DELETE / PHOTO
    # =================================================

    @app.route("/owner/menu/<int:menu_item_id>/edit", methods=["POST"])
    @roles_required("owner")
    def edit_menu_item(menu_item_id):
        item = (MenuItem.query.join(Restaurant).filter(
            MenuItem.id == menu_item_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        name = request.form.get("name", "").strip()
        price = parse_decimal(request.form.get("price", ""))
        if not name or price is None or price <= 0:
            flash("Valid food name and price are required.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=item.restaurant_id) + "#menu")
        item.name = name
        item.description = request.form.get("description", "").strip()
        item.category = request.form.get("category", "General").strip() or "General"
        item.compartment = request.form.get("compartment", "General").strip() or "General"
        item.price = money(price)
        if request.files.get("food_photo") and request.files["food_photo"].filename:
            old = item.image_url
            item.image_url = save_uploaded_image(request.files["food_photo"], f"food_{item.id}")
            delete_uploaded_image(old)
        db.session.commit()
        flash("Food item updated successfully.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=item.restaurant_id) + "#menu")

    @app.route("/owner/menu/<int:menu_item_id>/delete", methods=["POST"])
    @roles_required("owner")
    def delete_menu_item(menu_item_id):
        item = (MenuItem.query.join(Restaurant).filter(
            MenuItem.id == menu_item_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        restaurant_id = item.restaurant_id
        if item.orders:
            item.available = False
            flash("This food already has order history, so SmartServer disabled it instead of deleting historical data.")
        else:
            delete_uploaded_image(item.image_url)
            db.session.delete(item)
            flash("Food item deleted.")
        db.session.commit()
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant_id) + "#menu")

    @app.route("/owner/restaurant/<int:restaurant_id>/menu/search")
    @roles_required("owner")
    def owner_menu_search(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        q = request.args.get("q", "").strip()
        query = MenuItem.query.filter_by(restaurant_id=restaurant.id)
        if q:
            pattern = f"%{q}%"
            query = query.filter((MenuItem.name.ilike(pattern)) | (MenuItem.category.ilike(pattern)) | (MenuItem.compartment.ilike(pattern)) | (MenuItem.description.ilike(pattern)))
        return render_template("owner_restaurant.html", restaurant=restaurant, menu_items=query.order_by(MenuItem.category, MenuItem.name).all(), tables=restaurant.tables, table_statuses={}, reservations=[], donations=[], settlements=[], chefs=restaurant.chef_assignments, active_bookings=0, total_orders=0, total_restaurant_earnings=0, selected_date=datetime.now().date().isoformat(), selected_date_label=datetime.now().strftime("%d %b %Y"), previous_date="", next_date="", business_today=datetime.now().date().isoformat(), transaction_query="", daily_reservation_count=0, daily_customer_count=0, daily_completed_count=0, daily_no_show_count=0, daily_order_count=0, daily_transaction_count=0, daily_gross_total=0, daily_commission_total=0, daily_restaurant_net=0, daily_average_bill=0, daily_pending_payment_count=0, all_time_transaction_count=0, all_time_gross_total=0, all_time_commission_total=0, all_time_restaurant_net=0, total_paid_out=0, transaction_results=[])

    # =================================================
    # RESTAURANT PHOTOS
    # =================================================

    @app.route("/owner/restaurant/<int:restaurant_id>/photos/add", methods=["POST"])
    @roles_required("owner")
    def add_restaurant_photos(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        files = request.files.getlist("restaurant_photos")
        added = 0
        for file_storage in files:
            if not file_storage or not file_storage.filename:
                continue
            try:
                image_url = save_uploaded_image(file_storage, f"restaurant_{restaurant.id}")
            except ValueError as exc:
                flash(str(exc))
                continue
            db.session.add(RestaurantPhoto(
                restaurant_id=restaurant.id,
                image_url=image_url,
                caption=request.form.get("caption", "").strip()
            ))
            added += 1
        db.session.commit()
        flash(f"{added} restaurant photo(s) added.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#photos")

    @app.route("/owner/restaurant/photo/<int:photo_id>/delete", methods=["POST"])
    @roles_required("owner")
    def delete_restaurant_photo(photo_id):
        photo = (RestaurantPhoto.query.join(Restaurant).filter(
            RestaurantPhoto.id == photo_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        restaurant_id = photo.restaurant_id
        delete_uploaded_image(photo.image_url)
        db.session.delete(photo)
        db.session.commit()
        flash("Restaurant photo deleted.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant_id) + "#photos")

    # =================================================
    # TABLE EDIT / DELETE / SECTION SETTINGS
    # =================================================

    @app.route("/owner/table/<int:table_id>/edit", methods=["POST"])
    @roles_required("owner")
    def edit_restaurant_table(table_id):
        table = (RestaurantTable.query.join(Restaurant).filter(
            RestaurantTable.id == table_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        table_name = request.form.get("table_name", "").strip()
        try:
            capacity = int(request.form.get("capacity", ""))
        except (TypeError, ValueError):
            capacity = 0
        if not table_name or capacity <= 0:
            flash("Enter a valid table name and capacity.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=table.restaurant_id) + "#tables")
        duplicate = RestaurantTable.query.filter(RestaurantTable.restaurant_id == table.restaurant_id, RestaurantTable.table_name == table_name, RestaurantTable.id != table.id).first()
        if duplicate:
            flash("That table name already exists.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=table.restaurant_id) + "#tables")
        table.table_name = table_name
        table.capacity = capacity
        mode = request.form.get("availability_mode", "REGULAR").upper()
        table.availability_mode = "SECTION" if mode == "SECTION" else "REGULAR"
        table.section_name = request.form.get("section_name", "").strip() if table.availability_mode == "SECTION" else ""
        table.section_start_time = request.form.get("section_start_time", "").strip() if table.availability_mode == "SECTION" else None
        table.section_end_time = request.form.get("section_end_time", "").strip() if table.availability_mode == "SECTION" else None
        db.session.commit()
        flash("Table updated successfully.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=table.restaurant_id) + "#tables")

    @app.route("/owner/table/<int:table_id>/delete", methods=["POST"])
    @roles_required("owner")
    def delete_restaurant_table(table_id):
        table = (RestaurantTable.query.join(Restaurant).filter(
            RestaurantTable.id == table_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        if any(r.state in {"PENDING_PAYMENT", "CONFIRMED", "CHECKED_IN"} for r in table.reservations):
            table.active = False
            flash("Table has active reservation history, so it was deactivated instead of deleted.")
        else:
            db.session.delete(table)
            flash("Table deleted.")
        db.session.commit()
        return redirect(url_for("owner_restaurant_page", restaurant_id=table.restaurant_id) + "#tables")

    @app.route("/owner/table/<int:table_id>/activate", methods=["POST"])
    @roles_required("owner")
    def activate_restaurant_table(table_id):
        table = (RestaurantTable.query.join(Restaurant).filter(
            RestaurantTable.id == table_id,
            Restaurant.owner_id == current_user.id
        ).first_or_404())
        table.active = True
        db.session.commit()
        flash("Table activated and available for future bookings.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=table.restaurant_id) + "#tables")

    # =================================================
    # CUSTOMER TABLE AVAILABILITY API
    # =================================================

    @app.route("/restaurant/<int:restaurant_id>/available-tables")
    def available_tables(restaurant_id):
        process_expired_reservations()
        restaurant = get_public_restaurant(restaurant_id)
        booking_time_text = request.args.get("booking_time", "").strip()
        people = request.args.get("people", type=int) or 1
        try:
            booking_time = datetime.fromisoformat(booking_time_text)
            business_timezone = timezone(timedelta(hours=5, minutes=30))
            if booking_time.tzinfo is None:
                booking_time = booking_time.replace(tzinfo=business_timezone)
            booking_time = booking_time.astimezone(timezone.utc)
        except (TypeError, ValueError):
            return {"ok": False, "tables": [], "message": "Choose a valid reservation date and time."}, 400
        result = []
        for table in restaurant.tables:
            if table_is_available_for_time(table, booking_time, people):
                result.append({"id": table.id, "name": table.table_name, "capacity": table.capacity})
        return {"ok": True, "tables": result}

    # =================================================
    # OWNER RELEASE-FINE SETTINGS
    # =================================================

    @app.route("/owner/restaurant/<int:restaurant_id>/release-fine", methods=["POST"])
    @roles_required("owner")
    def update_release_fine(restaurant_id):
        restaurant = get_owner_restaurant(restaurant_id)
        amount = parse_decimal(request.form.get("release_fine_amount", "0"))
        if amount is None or amount < 0:
            flash("Enter a valid release fine amount.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))
        restaurant.release_fine_amount = money(amount)
        db.session.commit()
        flash("Table release fine updated.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#reservations")

    # =================================================
    # CUSTOMER RELEASE TABLE / OWNER FORCE RELEASE
    # =================================================

    @app.route("/reservation/<int:reservation_id>/release", methods=["POST"])
    @roles_required("customer")
    def customer_release_table(reservation_id):
        reservation = Reservation.query.filter_by(id=reservation_id, customer_id=current_user.id).first_or_404()
        if reservation.state != "CHECKED_IN":
            flash("The table can be released only after you have checked in.")
            return redirect(url_for("customer_dashboard"))
        reservation.state = "COMPLETED"
        reservation.release_status = "CUSTOMER_RELEASED"
        reservation.released_at = utc_now()
        reservation.release_fine_amount = money("0.00")
        reservation.release_fine_paid = True
        for order in reservation.orders:
            if order.state not in {"CANCELLED", "SERVED"}:
                order.state = "SERVED"
        db.session.commit()
        flash("Table released successfully. It is now available to the restaurant.")
        return redirect(url_for("customer_dashboard"))

    @app.route("/owner/reservation/<int:reservation_id>/force-release", methods=["POST"])
    @roles_required("owner")
    def owner_force_release(reservation_id):
        reservation = Reservation.query.get_or_404(reservation_id)
        if reservation.restaurant.owner_id != current_user.id:
            abort(403)
        reservation.state = "COMPLETED"
        reservation.released_at = utc_now()
        apply_release_consequences(reservation)
        for order in reservation.orders:
            if order.state not in {"CANCELLED", "SERVED"}:
                order.state = "SERVED"
        db.session.commit()
        flash("Table force-released by owner." + (f" Fine ₹{reservation.release_fine_amount} is now due." if reservation.release_fine_amount > 0 else ""))
        return redirect(url_for("owner_restaurant_page", restaurant_id=reservation.restaurant_id) + "#reservations")

    # =================================================
    # ARRIVAL EXTENSION
    # =================================================

    @app.route("/reservation/<int:reservation_id>/arrival-extension", methods=["POST"])
    @roles_required("customer")
    def create_arrival_extension(reservation_id):
        reservation = Reservation.query.filter_by(id=reservation_id, customer_id=current_user.id).first_or_404()
        if reservation.state != "CONFIRMED":
            flash("Arrival extension is available only while your reservation is awaiting arrival.")
            return redirect(url_for("customer_dashboard"))

        now = utc_now()
        booking_time = reservation.booking_time
        if booking_time.tzinfo is None:
            booking_time = booking_time.replace(tzinfo=timezone.utc)

        if now < booking_time:
            flash("Arrival extension becomes available only at your booking time.")
            return redirect(url_for("customer_dashboard"))

        deadline = reservation.arrival_deadline
        if deadline is not None and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)

        if deadline is not None and now >= deadline:
            process_expired_reservations()
            flash("Your arrival deadline has expired. The +5 minute extension can no longer be purchased.")
            return redirect(url_for("customer_dashboard"))

        # One unpaid extension request at a time avoids duplicate fees.
        pending_extension = ArrivalExtension.query.filter_by(
            reservation_id=reservation.id,
            state="PENDING",
            verified=False
        ).first()
        if pending_extension is not None:
            return redirect(url_for(
                "arrival_extension_payment",
                extension_id=pending_extension.id
            ))

        count = max(
            (item.extension_number for item in reservation.arrival_extensions),
            default=0
        )
        minutes = 5
        fee = Decimal("10.00") * (Decimal("2") ** count)
        extension = ArrivalExtension(
            reservation_id=reservation.id,
            extension_number=count + 1,
            minutes_added=minutes,
            fee_amount=money(fee),
            provider=str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper(),
            provider_reference="EXT-" + uuid.uuid4().hex.upper(),
            state="PENDING"
        )
        db.session.add(extension)
        db.session.commit()
        return redirect(url_for("arrival_extension_payment", extension_id=extension.id))

    @app.route("/arrival-extension/<int:extension_id>/payment")
    @roles_required("customer")
    def arrival_extension_payment(extension_id):
        extension = ArrivalExtension.query.get_or_404(extension_id)
        if extension.reservation.customer_id != current_user.id:
            abort(403)
        razorpay_order_id = None
        error = None
        if razorpay_enabled() and extension.state != "PAID":
            try:
                validate_razorpay_configuration()
                if extension.gateway_order_id:
                    razorpay_order_id = extension.gateway_order_id
                else:
                    client = get_razorpay_client()
                    gateway_order = client.order.create(data={
                        "amount": int(money(extension.fee_amount) * Decimal("100")),
                        "currency": "INR",
                        "receipt": extension.provider_reference,
                        "partial_payment": False,
                        "notes": {"smartserver_extension_id": str(extension.id), "reservation_id": str(extension.reservation_id)}
                    })
                    razorpay_order_id = gateway_order.get("id")
                    extension.gateway_order_id = razorpay_order_id
                    db.session.commit()
            except Exception as exc:
                db.session.rollback()
                error = str(exc)
        return render_template("arrival_extension_payment.html", extension=extension, razorpay_key_id=app.config.get("RAZORPAY_KEY_ID", ""), razorpay_order_id=razorpay_order_id, razorpay_error=error, payment_provider=str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper())

    @app.route("/arrival-extension/<int:extension_id>/verify", methods=["POST"])
    @roles_required("customer")
    def verify_arrival_extension(extension_id):
        extension = ArrivalExtension.query.get_or_404(extension_id)
        reservation = extension.reservation

        if reservation.customer_id != current_user.id:
            abort(403)

        # Repeated callbacks must never add the same five minutes twice.
        if extension.state == "PAID" and extension.verified:
            return {"ok": True, "redirect_url": url_for("customer_dashboard")}

        if extension.state != "PENDING" or extension.verified:
            return {"ok": False, "message": "This extension is not awaiting payment."}, 400

        if reservation.state != "CONFIRMED":
            return {"ok": False, "message": "This reservation is no longer awaiting arrival."}, 400

        provider = str(app.config.get("PAYMENT_PROVIDER", "DEMO")).strip().upper()

        if provider == "DEMO":
            # DEMO is an explicitly simulated payment mode. The existing
            # checkout page posts to this endpoint to complete that simulation.
            extension.state = "PAID"
            extension.verified = True
            extension.paid_at = utc_now()

        elif provider == "RAZORPAY":
            data = request.get_json(silent=True) or {}
            payment_id = str(data.get("razorpay_payment_id", "")).strip()
            order_id = str(data.get("razorpay_order_id", "")).strip()
            signature = str(data.get("razorpay_signature", "")).strip()
            secret = str(app.config.get("RAZORPAY_KEY_SECRET", "") or "").strip()

            if not payment_id or not order_id or not signature or not secret:
                return {"ok": False, "message": "Missing Razorpay payment verification details."}, 400
            if order_id != extension.gateway_order_id:
                return {"ok": False, "message": "Extension payment order does not match."}, 400

            expected = hmac.new(
                secret.encode("utf-8"),
                f"{order_id}|{payment_id}".encode("utf-8"),
                hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return {"ok": False, "message": "Extension payment signature verification failed."}, 400

            try:
                client = get_razorpay_client()
                gateway_payment = client.payment.fetch(payment_id)
            except Exception:
                return {"ok": False, "message": "Unable to verify the payment with Razorpay. Please retry."}, 400

            expected_amount = int(money(extension.fee_amount) * Decimal("100"))
            if (
                gateway_payment.get("order_id") != extension.gateway_order_id
                or int(gateway_payment.get("amount", 0)) != expected_amount
                or str(gateway_payment.get("currency", "INR")).upper() != "INR"
                or str(gateway_payment.get("status", "")).lower() != "captured"
            ):
                return {"ok": False, "message": "Extension payment was not captured for the correct amount."}, 400

            extension.gateway_payment_id = payment_id
            extension.state = "PAID"
            extension.verified = True
            extension.paid_at = utc_now()

        else:
            return {"ok": False, "message": "The configured payment provider is not supported for arrival extensions."}, 400

        # Only verified payments update the reservation deadline and fee.
        reservation.arrival_extension_minutes = (
            int(reservation.arrival_extension_minutes or 0)
            + int(extension.minutes_added)
        )
        reservation.arrival_extension_fee = money(
            (reservation.arrival_extension_fee or Decimal("0.00"))
            + money(extension.fee_amount)
        )
        if reservation.arrival_deadline:
            reservation.arrival_deadline = reservation.arrival_deadline + timedelta(
                minutes=extension.minutes_added
            )

        db.session.commit()

        if provider == "DEMO":
            return {
                "ok": True,
                "message": "DEMO payment recorded; no real money was transferred.",
                "redirect_url": url_for("customer_dashboard")
            }

        return {"ok": True, "redirect_url": url_for("customer_dashboard")}


    # BILL / PAYMENT HISTORY
    # =================================================

    @app.route("/customer/bill/<int:reservation_id>")
    @roles_required("customer")
    def customer_bill(reservation_id):
        reservation = Reservation.query.filter_by(id=reservation_id, customer_id=current_user.id).first_or_404()
        if not reservation.payment or reservation.payment.state != "PAID" or not reservation.payment.verified:
            flash("Bill is available after verified payment.")
            return redirect(url_for("customer_dashboard"))
        return render_template("bill.html", reservation=reservation, payment=reservation.payment)

    # =================================================
    # TWO REVIEWS AFTER RELEASE
    # =================================================

    @app.route("/reservation/<int:reservation_id>/reviews", methods=["POST"])
    @roles_required("customer")
    def submit_reservation_reviews(reservation_id):
        reservation = Reservation.query.filter_by(id=reservation_id, customer_id=current_user.id).first_or_404()
        if reservation.state != "COMPLETED" or reservation.release_status == "NOT_RELEASED":
            flash("Reviews become available after the table is released.")
            return redirect(url_for("customer_dashboard"))
        try:
            restaurant_rating = int(request.form.get("restaurant_rating", "0"))
            smartserver_rating = int(request.form.get("smartserver_rating", "0"))
        except ValueError:
            restaurant_rating = smartserver_rating = 0
        if not 1 <= restaurant_rating <= 5 or not 1 <= smartserver_rating <= 5:
            flash("Please select ratings from 1 to 5 stars.")
            return redirect(url_for("customer_dashboard"))
        if reservation.restaurant_review is None:
            db.session.add(RestaurantReview(reservation_id=reservation.id, restaurant_id=reservation.restaurant_id, customer_id=current_user.id, rating=restaurant_rating, comment=request.form.get("restaurant_comment", "").strip()))
        else:
            reservation.restaurant_review.rating = restaurant_rating
            reservation.restaurant_review.comment = request.form.get("restaurant_comment", "").strip()
        if reservation.smartserver_review is None:
            db.session.add(SmartServerReview(reservation_id=reservation.id, customer_id=current_user.id, rating=smartserver_rating, comment=request.form.get("smartserver_comment", "").strip()))
        else:
            reservation.smartserver_review.rating = smartserver_rating
            reservation.smartserver_review.comment = request.form.get("smartserver_comment", "").strip()
        db.session.commit()
        flash("Thank you. Your restaurant and SmartServer reviews were submitted.")
        return redirect(url_for("customer_dashboard"))

    # =================================================
    # RESTAURANT MARKETPLACE COLLABORATION
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/platform-collaboration",
        methods=["POST"]
    )
    @roles_required(
        "owner"
    )
    def update_restaurant_platform_collaboration(
        restaurant_id
    ):

        restaurant = get_owner_restaurant(restaurant_id)

        platform = (
            request.form.get("platform", "")
            .strip()
            .upper()
        )

        relationship_status = (
            request.form.get("relationship_status", "NOT_PARTNERED")
            .strip()
            .upper()
        )

        notes = request.form.get("notes", "").strip()

        allowed_platforms = {
            "ZEPTO",
            "SWIGGY",
            "ZOMATO",
            "ONDC",
            "OTHER"
        }
        allowed_statuses = {
            "NOT_PARTNERED",
            "PARTNERED",
            "APPLIED",
            "INTERESTED"
        }

        if platform not in allowed_platforms:
            flash("Please select a supported marketplace partner.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#partner-hub")

        if relationship_status not in allowed_statuses:
            flash("Please select a valid collaboration status.", "error")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id) + "#partner-hub")

        collaboration = (
            RestaurantPlatformCollaboration.query
            .filter_by(
                restaurant_id=restaurant.id,
                platform=platform
            )
            .first()
        )

        if collaboration is None:
            collaboration = RestaurantPlatformCollaboration(
                restaurant_id=restaurant.id,
                platform=platform
            )
            db.session.add(collaboration)

        collaboration.relationship_status = relationship_status
        collaboration.notes = notes
        collaboration.updated_at = utc_now()
        db.session.commit()

        flash(
            f"{platform.title()} collaboration information updated for {restaurant.name}."
        )

        return redirect(
            url_for(
                "owner_restaurant_page",
                restaurant_id=restaurant.id
            ) + "#partner-hub"
        )


    # =================================================
    # DAILY OWNER CHARGE LEDGER
    # =================================================

    COMMISSION_MINIMUM_24_HOUR_PAYMENT = Decimal("1.00")
    COMMISSION_LATE_CHARGE = Decimal("10.00")

    def daily_owner_extra_charge_due(restaurant_id, utc_start, utc_end):
        """
        Sum customer extra charges that were actually included in verified
        restaurant payments during the selected business day. These charges
        are only collected from the owner when the admin enables the policy
        on that restaurant.
        """
        value = (
            db.session.query(func.coalesce(func.sum(Payment.surcharge_amount), 0))
            .join(Reservation, Payment.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant_id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )
        return money(value)

    def daily_commission_due_amount(restaurant_id, business_date):
        local_start = datetime.combine(
            business_date,
            datetime.min.time(),
            tzinfo=BUSINESS_TIMEZONE
        )
        local_end = local_start + timedelta(days=1)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = local_end.astimezone(timezone.utc)

        value = (
            db.session.query(func.coalesce(func.sum(Payment.platform_commission), 0))
            .join(Reservation, Payment.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant_id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None),
                Payment.paid_at >= utc_start,
                Payment.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )
        return money(value)

    def commission_payment_made_within_24_hours(restaurant_id, business_date):
        """
        Return True when the owner made at least ₹1 toward SmartServer
        commission during the 24 hours beginning at the business-day start.

        This is deliberately based on completed PAID owner-to-admin payouts,
        not on a CREATED/PROCESSING Razorpay order, so an unpaid checkout
        cannot suppress the late-payment charge.
        """
        local_start = datetime.combine(
            business_date,
            datetime.min.time(),
            tzinfo=BUSINESS_TIMEZONE
        )
        window_end = local_start + timedelta(hours=24)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = window_end.astimezone(timezone.utc)

        paid_amount = (
            db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
            .filter(
                CommissionPayout.restaurant_id == restaurant_id,
                CommissionPayout.status == "PAID",
                CommissionPayout.paid_at.isnot(None),
                CommissionPayout.paid_at >= utc_start,
                CommissionPayout.paid_at < utc_end
            )
            .scalar()
            or Decimal("0.00")
        )

        commission_due = daily_commission_due_amount(restaurant_id, business_date)
        required_minimum = min(
            COMMISSION_MINIMUM_24_HOUR_PAYMENT,
            commission_due
        )

        if required_minimum <= Decimal("0.00"):
            return True

        return money(paid_amount) >= required_minimum

    def commission_late_charge_for_date(restaurant_id, business_date, at_datetime=None):
        """
        Calculate the ₹10 missed-payment charge for one completed business
        day. The charge applies only after the full 24-hour window has passed
        and only when that day had commission due but no owner payment of at
        least ₹1 was completed in that window.
        """
        if at_datetime is None:
            at_datetime = utc_now()

        local_start = datetime.combine(
            business_date,
            datetime.min.time(),
            tzinfo=BUSINESS_TIMEZONE
        )
        window_end = local_start + timedelta(hours=24)
        window_end_utc = window_end.astimezone(timezone.utc)

        if at_datetime.tzinfo is None:
            at_datetime = at_datetime.replace(tzinfo=timezone.utc)
        else:
            at_datetime = at_datetime.astimezone(timezone.utc)

        if at_datetime < window_end_utc:
            return Decimal("0.00")

        commission_due = daily_commission_due_amount(restaurant_id, business_date)
        if commission_due <= Decimal("0.00"):
            return Decimal("0.00")

        if commission_payment_made_within_24_hours(restaurant_id, business_date):
            return Decimal("0.00")

        return COMMISSION_LATE_CHARGE

    def all_time_commission_late_charges(restaurant_id, at_datetime=None):
        """
        Return all earned ₹10 late charges for completed business days.
        Existing PAID/FAILED/CANCELLED payout records do not themselves
        create a charge; only a completed 24-hour window without a ₹1 payment
        does.
        """
        if at_datetime is None:
            at_datetime = utc_now()

        local_now = at_datetime.astimezone(BUSINESS_TIMEZONE) if at_datetime.tzinfo else at_datetime.replace(tzinfo=timezone.utc).astimezone(BUSINESS_TIMEZONE)
        first_paid_at = (
            db.session.query(func.min(Payment.paid_at))
            .join(Reservation, Payment.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant_id,
                Payment.state == "PAID",
                Payment.verified.is_(True),
                Payment.paid_at.isnot(None)
            )
            .scalar()
        )

        if first_paid_at is None:
            return Decimal("0.00")

        if isinstance(first_paid_at, str):
            try:
                first_paid_at = datetime.fromisoformat(first_paid_at)
            except ValueError:
                return Decimal("0.00")

        if first_paid_at.tzinfo is None:
            first_paid_at = first_paid_at.replace(tzinfo=timezone.utc)

        first_due_date = first_paid_at.astimezone(BUSINESS_TIMEZONE).date()

        today = local_now.date()
        total = Decimal("0.00")
        cursor = first_due_date
        while cursor <= today:
            total += commission_late_charge_for_date(
                restaurant_id,
                cursor,
                at_datetime=at_datetime
            )
            cursor += timedelta(days=1)

        return money(total)

    def all_time_owner_commission_due(restaurant):
        """Return all historical SmartServer commission plus earned late charges."""
        all_commission = (
            db.session.query(func.coalesce(func.sum(Payment.platform_commission), 0))
            .join(Reservation, Payment.reservation_id == Reservation.id)
            .filter(
                Reservation.restaurant_id == restaurant.id,
                Payment.state == "PAID",
                Payment.verified.is_(True)
            )
            .scalar()
            or Decimal("0.00")
        )
        all_commission = money(all_commission)

        late_charges = all_time_commission_late_charges(restaurant.id)
        total_due = money(all_commission + late_charges)

        return (
            all_commission,
            money(late_charges),
            total_due
        )

    def daily_owner_due_total(restaurant, business_date):
        local_start = datetime.combine(business_date, datetime.min.time(), tzinfo=BUSINESS_TIMEZONE)
        local_end = local_start + timedelta(days=1)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = local_end.astimezone(timezone.utc)

        commission_due = daily_commission_due_amount(restaurant.id, business_date)

        extra_charge_due = (
            daily_owner_extra_charge_due(restaurant.id, utc_start, utc_end)
            if restaurant.admin_charge_collection_enabled
            else Decimal("0.00")
        )
        return commission_due, money(extra_charge_due), money(commission_due + extra_charge_due)

    # =================================================
    # OWNER COMMISSION PAYOUT
    # =================================================

    @app.route(
        "/owner/restaurant/<int:restaurant_id>/commission-payout",
        methods=["POST"]
    )
    @roles_required("owner")
    def create_commission_payout(restaurant_id):

        restaurant = get_owner_restaurant(restaurant_id)
        business_date = utc_now().astimezone(BUSINESS_TIMEZONE).date()

        pending_payout = (
            CommissionPayout.query
            .filter_by(
                restaurant_id=restaurant.id,
                business_date=business_date
            )
            .filter(CommissionPayout.status.in_(["CREATED", "PROCESSING"]))
            .order_by(CommissionPayout.created_at.desc())
            .first()
        )

        if pending_payout is not None:
            return redirect(url_for("commission_payout_page", payout_id=pending_payout.id))

        local_start = datetime.combine(business_date, datetime.min.time(), tzinfo=BUSINESS_TIMEZONE)
        local_end = local_start + timedelta(days=1)
        utc_start = local_start.astimezone(timezone.utc)
        utc_end = local_end.astimezone(timezone.utc)

        commission_due, extra_charge_due, total_due = daily_owner_due_total(restaurant, business_date)
        all_time_commission_due, all_time_late_charge_due, all_time_owner_due = all_time_owner_commission_due(restaurant)

        commission_paid = (
            db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
            .filter(
                CommissionPayout.restaurant_id == restaurant.id,
                CommissionPayout.owner_id == current_user.id,
                CommissionPayout.status == "PAID"
            )
            .scalar()
            or Decimal("0.00")
        )
        commission_paid = money(commission_paid)
        commission_remaining = money(max(all_time_owner_due - commission_paid, Decimal("0.00")))

        if all_time_commission_due <= Decimal("0.00"):
            flash("There is no verified SmartServer commission due yet.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        if commission_remaining <= Decimal("0.00"):
            flash("All historical SmartServer commission and earned late charges are already paid in full.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        requested_amount = request.form.get("amount", "").strip()
        if requested_amount:
            payout_amount = parse_decimal(requested_amount)
        else:
            payout_amount = commission_remaining

        if payout_amount is None or payout_amount <= Decimal("0.00"):
            flash("Enter a valid commission payment amount.")
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        payout_amount = money(payout_amount)

        if payout_amount > commission_remaining:
            flash(
                f"The maximum SmartServer payment allowed is ₹{commission_remaining:.2f}. "
                f"All-time SmartServer commission is ₹{all_time_commission_due:.2f}, earned 24-hour late charges are ₹{all_time_late_charge_due:.2f}, "
                f"and ₹{commission_paid:.2f} has already been paid."
            )
            return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        payout = CommissionPayout(
            restaurant_id=restaurant.id,
            owner_id=current_user.id,
            business_date=business_date,
            amount=payout_amount,
            currency="INR",
            provider=str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper(),
            provider_reference=(
                f"SS-COM-{restaurant.id}-{business_date.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
            ),
            status="CREATED"
        )

        db.session.add(payout)
        db.session.commit()

        return redirect(url_for("commission_payout_page", payout_id=payout.id))


    @app.route("/owner/commission-payout/<int:payout_id>", methods=["GET", "POST"])
    @roles_required("owner")
    def commission_payout_page(payout_id):

        payout = CommissionPayout.query.filter_by(
            id=payout_id,
            owner_id=current_user.id
        ).first_or_404()

        razorpay_order_id = payout.gateway_order_id
        razorpay_error = None

        if (
            payout.status != "PAID"
            and str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper() == "RAZORPAY"
        ):
            try:
                validate_razorpay_configuration()
                if not razorpay_order_id:
                    razorpay_order_id = create_razorpay_commission_order(payout)
            except Exception as exc:
                db.session.rollback()
                payout.status = "FAILED"
                payout.failure_reason = str(exc)
                db.session.commit()
                razorpay_error = str(exc)

        return render_template(
            "commission_payout.html",
            payout=payout,
            restaurant=payout.restaurant,
            payment_provider=str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper(),
            razorpay_key_id=app.config.get("RAZORPAY_KEY_ID", ""),
            razorpay_order_id=razorpay_order_id,
            razorpay_theme_color=app.config.get("RAZORPAY_THEME_COLOR", "#00e5ff"),
            razorpay_error=razorpay_error
        )


    @app.route("/owner/commission-payout/<int:payout_id>/bill", methods=["GET"])
    @roles_required("owner")
    def commission_payout_bill(payout_id):
        payout = CommissionPayout.query.filter_by(id=payout_id, owner_id=current_user.id).first_or_404()
        if payout.status != "PAID":
            flash("The commission bill is available after the payment is completed.", "error")
            return redirect(url_for("commission_payout_page", payout_id=payout.id))
        return render_template("commission_bill.html", payout=payout, restaurant=payout.restaurant, owner=current_user)


    @app.route(
        "/owner/commission-payout/<int:payout_id>/razorpay/verify",
        methods=["POST"]
    )
    @roles_required("owner")
    def verify_commission_payout(payout_id):

        payout = CommissionPayout.query.filter_by(
            id=payout_id,
            owner_id=current_user.id
        ).first_or_404()

        if payout.status == "PAID":
            return {"ok": True, "redirect_url": url_for("owner_restaurant_page", restaurant_id=payout.restaurant_id)}

        data = request.get_json(silent=True) or {}
        payment_id = str(data.get("razorpay_payment_id", "")).strip()
        order_id = str(data.get("razorpay_order_id", "")).strip()
        signature = str(data.get("razorpay_signature", "")).strip()

        try:
            gateway_payment = verify_razorpay_commission_payment(
                payout, payment_id, order_id, signature
            )

            payout.gateway_payment_id = gateway_payment.get("id")
            payout.status = "PAID"
            payout.paid_at = utc_now()
            payout.failure_reason = None

            owner = db.session.get(User, payout.owner_id)
            admin = User.query.filter_by(role="admin", active=True).order_by(User.id.asc()).first()

            all_time_commission_due, all_time_late_charge_due, all_time_owner_due = all_time_owner_commission_due(payout.restaurant)

            total_paid = (
                db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
                .filter(
                    CommissionPayout.restaurant_id == payout.restaurant_id,
                    CommissionPayout.owner_id == payout.owner_id,
                    CommissionPayout.status == "PAID"
                )
                .scalar()
                or Decimal("0.00")
            )
            total_paid = money(total_paid)
            remaining_amount = money(max(all_time_owner_due - total_paid, Decimal("0.00")))

            message = (
                f"Restaurant {payout.restaurant.name} paid ₹{money(payout.amount):.2f} to SmartServer admin "
                f"for the current SmartServer commission cycle. All-time commission due: ₹{all_time_commission_due:.2f}. "
                f"Earned late charges: ₹{all_time_late_charge_due:.2f}. Total due: ₹{all_time_owner_due:.2f}. "
                f"Total paid: ₹{total_paid:.2f}. Remaining: ₹{remaining_amount:.2f}."
            )

            if owner is not None:
                create_notification(owner.id, "Commission payment successful", message, "COMMISSION_PAYMENT")

            if admin is not None:
                create_notification(admin.id, "Restaurant commission received", message, "COMMISSION_PAYMENT")

            db.session.commit()

            return {"ok": True, "redirect_url": url_for("owner_restaurant_page", restaurant_id=payout.restaurant_id)}

        except Exception as exc:
            db.session.rollback()
            payout.status = "FAILED"
            payout.failure_reason = str(exc)
            db.session.commit()
            return {"ok": False, "message": str(exc)}, 400


    @app.route(
        "/owner/commission-payout/<int:payout_id>/demo-confirm",
        methods=["POST"]
    )
    @roles_required("owner")
    def demo_confirm_commission_payout(payout_id):

        payout = CommissionPayout.query.filter_by(
            id=payout_id,
            owner_id=current_user.id
        ).first_or_404()

        if str(app.config.get("PAYMENT_PROVIDER", "DEMO")).upper() != "DEMO":
            abort(404)

        payout.status = "PAID"
        payout.paid_at = utc_now()
        payout.provider = "DEMO"

        owner = db.session.get(User, payout.owner_id)
        admin = User.query.filter_by(role="admin", active=True).order_by(User.id.asc()).first()

        all_time_commission_due, all_time_late_charge_due, all_time_owner_due = all_time_owner_commission_due(payout.restaurant)

        total_paid = (
            db.session.query(func.coalesce(func.sum(CommissionPayout.amount), 0))
            .filter(
                CommissionPayout.restaurant_id == payout.restaurant_id,
                CommissionPayout.owner_id == payout.owner_id,
                CommissionPayout.status == "PAID"
            )
            .scalar()
            or Decimal("0.00")
        )
        total_paid = money(total_paid)
        remaining_amount = money(max(all_time_owner_due - total_paid, Decimal("0.00")))

        message = (
            f"Restaurant {payout.restaurant.name} paid ₹{money(payout.amount):.2f} to SmartServer admin "
            f"for the current SmartServer commission cycle. All-time commission due: ₹{all_time_commission_due:.2f}. "
            f"Earned late charges: ₹{all_time_late_charge_due:.2f}. Total due: ₹{all_time_owner_due:.2f}. "
            f"Total paid: ₹{total_paid:.2f}. Remaining: ₹{remaining_amount:.2f}."
        )
        if owner is not None:
            create_notification(owner.id, "Commission payment recorded", message, "COMMISSION_PAYMENT")
        if admin is not None:
            create_notification(admin.id, "Restaurant commission received", message, "COMMISSION_PAYMENT")

        db.session.commit()
        flash(f"Commission payment of ₹{money(payout.amount):.2f} completed successfully.")
        return redirect(url_for("owner_restaurant_page", restaurant_id=payout.restaurant_id))


    @app.route("/notifications/<int:notification_id>/read", methods=["POST"])
    @login_required
    def mark_notification_read(notification_id):

        notification = Notification.query.filter_by(
            id=notification_id,
            user_id=current_user.id
        ).first_or_404()
        notification.is_read = True
        db.session.commit()

        if current_user.role == "admin":
            return redirect(url_for("admin_dashboard"))

        if current_user.role == "owner":
            restaurant = Restaurant.query.filter_by(owner_id=current_user.id).order_by(Restaurant.created_at.desc()).first()
            if restaurant:
                return redirect(url_for("owner_restaurant_page", restaurant_id=restaurant.id))

        return redirect(url_for("dashboard"))


    # =================================================
    # ADMIN RESTAURANT UNAPPROVE
    # =================================================

    @app.route("/platform-admin/restaurant/<int:restaurant_id>/unapprove", methods=["POST"])
    @roles_required("admin")
    def unapprove_restaurant(restaurant_id):
        restaurant = Restaurant.query.get_or_404(restaurant_id)
        restaurant.approved = False
        restaurant.active = False
        db.session.commit()
        flash("Restaurant has been unapproved and removed from the public marketplace.")
        return redirect(url_for("admin_dashboard"))

    # =================================================
    # ERROR HANDLERS
    # =================================================

    @app.errorhandler(403)
    def forbidden(error):

        return render_template(
            "403.html"
        ), 403


    @app.errorhandler(404)
    def not_found(error):

        return render_template(
            "404.html"
        ), 404


    @app.errorhandler(500)
    def internal_error(error):

        db.session.rollback()

        return render_template(
            "500.html"
        ), 500


    # =================================================
    # DATABASE INITIALIZATION
    # =================================================

    with app.app_context():

        db.create_all()

        # Lightweight schema upgrade for existing SQLite/PostgreSQL databases.
        schema_columns = {
            "restaurants": {
                "release_fine_amount": "NUMERIC(10,2) DEFAULT 0.00",
                "commission_percent": "NUMERIC(5,2) DEFAULT 2.50",
                "admin_charge_collection_enabled": "BOOLEAN DEFAULT FALSE",
                "latitude": "NUMERIC(10,7)",
                "longitude": "NUMERIC(10,7)",
                "map_verification_status": "VARCHAR(30) DEFAULT 'PENDING'",
                "map_verified_at": "TIMESTAMP",
                "map_verified_by_admin_id": "INTEGER",
                "map_verified_place_id": "VARCHAR(255)",
                "map_verified_address": "VARCHAR(500)",
                "map_verification_evidence_url": "VARCHAR(1000)",
                "map_verification_note": "TEXT",
                "delivery_charge_per_km": "NUMERIC(10,2) DEFAULT 0.00",
                "owner_current_address": "VARCHAR(500)",
                "owner_address_verification_status": "VARCHAR(30) DEFAULT 'PENDING'",
                "owner_address_verified_at": "TIMESTAMP",
                "owner_address_verified_by_admin_id": "INTEGER",
                "owner_address_verified_text": "VARCHAR(500)",
                "owner_submitted_maps_url": "VARCHAR(1000)",
                "owner_mobile": "VARCHAR(30)",
                "opening_time": "VARCHAR(5) DEFAULT '00:00'",
                "closing_time": "VARCHAR(5) DEFAULT '23:59'"
            },
            "menu_items": {"image_url": "VARCHAR(500) DEFAULT ''", "compartment": "VARCHAR(100) DEFAULT 'General'"},
            "restaurant_tables": {"availability_mode": "VARCHAR(20) DEFAULT 'REGULAR'", "section_name": "VARCHAR(100) DEFAULT ''", "section_start_time": "VARCHAR(5)", "section_end_time": "VARCHAR(5)"},
            "reservations": {
                "release_status": "VARCHAR(30) DEFAULT 'NOT_RELEASED'",
                "released_at": "TIMESTAMP",
                "release_fine_amount": "NUMERIC(10,2) DEFAULT 0.00",
                "release_fine_paid": "BOOLEAN DEFAULT FALSE",
                "arrival_extension_minutes": "INTEGER DEFAULT 0",
                "arrival_extension_fee": "NUMERIC(10,2) DEFAULT 0.00",
                "order_type": "VARCHAR(20) DEFAULT 'DINE_IN'",
                "takeaway_method": "VARCHAR(30)",
                "customer_location_text": "VARCHAR(500)",
                "customer_latitude": "NUMERIC(10,7)",
                "customer_longitude": "NUMERIC(10,7)",
                "route_distance_km": "NUMERIC(10,3)",
                "delivery_charge_amount": "NUMERIC(10,2) DEFAULT 0.00",
                "fulfillment_status": "VARCHAR(40) DEFAULT 'NOT_APPLICABLE'",
                "fulfillment_otp_hash": "VARCHAR(128)",
                "fulfillment_otp_sent_at": "TIMESTAMP",
                "handoff_verified_at": "TIMESTAMP",
                "customer_received_at": "TIMESTAMP",
                "delivery_partner_user_id": "INTEGER"
            },
            "users": {"food_surcharge_amount": "NUMERIC(10,2) DEFAULT 0.00"},
            "payments": {"surcharge_amount": "NUMERIC(10,2) DEFAULT 0.00"},
            "organizations": {
                "ngo_penalty_due": "NUMERIC(10,2) DEFAULT 0.00",
                "ngo_penalty_order_id": "VARCHAR(255)",
                "ngo_penalty_payment_id": "VARCHAR(255)"
            },
            "donations": {
                "no_show_at": "TIMESTAMP",
                "collection_start_at": "TIMESTAMP",
                "collection_end_at": "TIMESTAMP",
                "expired_at": "TIMESTAMP",
                "reoffer_count": "INTEGER DEFAULT 0"
            },
            "chef_assignments": {"experience_years": "NUMERIC(4,1) DEFAULT 0", "qualification": "VARCHAR(180) DEFAULT ''", "contact_number": "VARCHAR(30) DEFAULT ''"},
            "delivery_partner_assignments": {
                "contact_number": "VARCHAR(30) DEFAULT ''",
                "vehicle_type": "VARCHAR(80) DEFAULT ''",
                "approved_at": "TIMESTAMP"
            },
            "orders": {"handled_by_chef_id": "INTEGER", "handled_at": "TIMESTAMP"}
        }
        db.create_all()

        inspector = inspect(db.engine)
        for table_name, columns in schema_columns.items():
            existing = {column["name"] for column in inspector.get_columns(table_name)} if inspector.has_table(table_name) else set()
            for column_name, column_sql in columns.items():
                if column_name not in existing:
                    try:
                        db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}"))
                    except Exception:
                        db.session.rollback()
        try:
            db.session.execute(text("UPDATE restaurants SET commission_percent = 2.50 WHERE commission_percent IS NULL OR commission_percent = 10.00"))
            db.session.execute(text("UPDATE menu_items SET compartment = category WHERE compartment IS NULL OR compartment = ''"))
            db.session.commit()
        except Exception:
            db.session.rollback()
        db.create_all()


        admin_email = (

            app.config.get(
                "ADMIN_EMAIL",
                "admin@smartserver.local"
            )

            .strip()

            .lower()

        )


        admin_password = app.config.get(
            "ADMIN_PASSWORD",
            "ChangeMe123!"
        )


        admin = (

            User.query

            .filter_by(
                email=admin_email
            )

            .first()

        )


        if admin is None:

            admin = User(

                full_name="Platform Admin",

                email=admin_email,

                password_hash=(

                    generate_password_hash(
                        admin_password
                    )

                ),

                role="admin",

                active=True

            )


            db.session.add(
                admin
            )

            db.session.commit()


    return app


# =================================================
# APPLICATION INSTANCE
# =================================================

app = create_app()


# =================================================
# RUN APPLICATION
# =================================================

if __name__ == "__main__":

    app.run(

        host="0.0.0.0",

        port=5000,

        debug=True

    )
