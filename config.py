import os

from dotenv import load_dotenv


# ============================================================
# LOAD ENVIRONMENT VARIABLES
# ============================================================

load_dotenv()


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def env_string(name, default=""):
    """
    Read an environment variable safely.
    Removes accidental spaces around the value.
    """
    value = os.getenv(name, default)

    if value is None:
        return ""

    return str(value).strip()


def env_bool(name, default=False):
    """
    Read TRUE/FALSE environment variables safely.
    """
    value = env_string(name, "true" if default else "false")

    return value.lower() in {
        "true",
        "1",
        "yes",
        "on"
    }


def env_int(name, default):
    """
    Read integer environment variables safely.
    """
    value = env_string(name, str(default))

    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def env_float(name, default):
    """
    Read floating-point environment variables safely.
    """
    value = env_string(name, str(default))

    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


# ============================================================
# APPLICATION CONFIGURATION
# ============================================================

def get_config():

    # --------------------------------------------------------
    # PAYMENT PROVIDER
    # --------------------------------------------------------

    payment_provider = env_string(
        "PAYMENT_PROVIDER",
        "DEMO"
    ).upper()

    supported_payment_providers = {
        "DEMO",
        "RAZORPAY",
        "CASHFREE",
        "PHONEPE"
    }

    if payment_provider not in supported_payment_providers:
        payment_provider = "DEMO"

    # --------------------------------------------------------
    # RAZORPAY
    # --------------------------------------------------------

    razorpay_key_id = env_string(
        "RAZORPAY_KEY_ID"
    )

    razorpay_key_secret = env_string(
        "RAZORPAY_KEY_SECRET"
    )

    razorpay_webhook_secret = env_string(
        "RAZORPAY_WEBHOOK_SECRET"
    )

    # --------------------------------------------------------
    # WEBHOOK SECRET
    # --------------------------------------------------------

    payment_webhook_secret = env_string(
        "PAYMENT_WEBHOOK_SECRET"
    )

    # If the generic webhook secret is not supplied,
    # use Razorpay's webhook secret when Razorpay is active.
    if (
        not payment_webhook_secret
        and payment_provider == "RAZORPAY"
    ):
        payment_webhook_secret = razorpay_webhook_secret

    return {

        # ====================================================
        # FLASK SECURITY
        # ====================================================

        "SECRET_KEY": env_string(
            "SECRET_KEY",
            "development-secret-key-change-me"
        ),

        "SESSION_COOKIE_SECURE": env_bool(
            "SESSION_COOKIE_SECURE",
            False
        ),

        "SESSION_COOKIE_HTTPONLY": True,

        "SESSION_COOKIE_SAMESITE": "Lax",


        # ====================================================
        # DATABASE
        # ====================================================

        "SQLALCHEMY_DATABASE_URI": env_string(
            "DATABASE_URL",
            "sqlite:///smartserver.db"
        ),

        "SQLALCHEMY_TRACK_MODIFICATIONS": False,


        # ====================================================
        # APPLICATION URL
        # ====================================================

        "APP_URL": env_string(
            "APP_URL",
            "http://127.0.0.1:5000"
        ).rstrip("/"),


        # ====================================================
        # PLATFORM ADMIN
        # ====================================================

        "ADMIN_EMAIL": env_string(
            "ADMIN_EMAIL",
            "admin@smartserver.local"
        ).lower(),

        "ADMIN_PASSWORD": env_string(
            "ADMIN_PASSWORD",
            "ChangeMe123!"
        ),


        # ====================================================
        # PRIMARY OWNER EMAIL
        # ====================================================

        "PRIMARY_OWNER_EMAIL": env_string(
            "PRIMARY_OWNER_EMAIL"
        ).lower(),


        # ====================================================
        # BACKUP OWNER EMAIL
        # ====================================================

        "BACKUP_OWNER_EMAIL": env_string(
            "BACKUP_OWNER_EMAIL"
        ).lower(),


        # ====================================================
        # EMAIL CONFIGURATION
        # ====================================================

        "MAIL_SERVER": env_string(
            "MAIL_SERVER",
            "smtp.gmail.com"
        ),

        "MAIL_PORT": env_int(
            "MAIL_PORT",
            587
        ),

        "MAIL_USE_TLS": env_bool(
            "MAIL_USE_TLS",
            True
        ),

        "MAIL_USE_SSL": env_bool(
            "MAIL_USE_SSL",
            False
        ),

        "MAIL_USERNAME": env_string(
            "MAIL_USERNAME"
        ),

        "MAIL_PASSWORD": env_string(
            "MAIL_PASSWORD"
        ),

        "MAIL_DEFAULT_SENDER": env_string(
            "MAIL_DEFAULT_SENDER"
        ),


        # ====================================================
        # PAYMENT PROVIDER
        # ====================================================

        "PAYMENT_PROVIDER": payment_provider,


        # ====================================================
        # PAYMENT WEBHOOK SECURITY
        # ====================================================

        "PAYMENT_WEBHOOK_SECRET": payment_webhook_secret,


        # ====================================================
        # RAZORPAY CONFIGURATION
        # ====================================================

        "RAZORPAY_KEY_ID": razorpay_key_id,

        "RAZORPAY_KEY_SECRET": razorpay_key_secret,

        "RAZORPAY_WEBHOOK_SECRET": razorpay_webhook_secret,

        "RAZORPAY_THEME_COLOR": env_string(
            "RAZORPAY_THEME_COLOR",
            "#00e5ff"
        ),


        # ====================================================
        # CASHFREE CONFIGURATION
        # ====================================================

        "CASHFREE_APP_ID": env_string(
            "CASHFREE_APP_ID"
        ),

        "CASHFREE_SECRET_KEY": env_string(
            "CASHFREE_SECRET_KEY"
        ),

        "CASHFREE_ENVIRONMENT": env_string(
            "CASHFREE_ENVIRONMENT",
            "SANDBOX"
        ).upper(),


        # ====================================================
        # PHONEPE CONFIGURATION
        # ====================================================

        "PHONEPE_MERCHANT_ID": env_string(
            "PHONEPE_MERCHANT_ID"
        ),

        "PHONEPE_SALT_KEY": env_string(
            "PHONEPE_SALT_KEY"
        ),

        "PHONEPE_SALT_INDEX": env_string(
            "PHONEPE_SALT_INDEX",
            "1"
        ),

        "PHONEPE_ENVIRONMENT": env_string(
            "PHONEPE_ENVIRONMENT",
            "SANDBOX"
        ).upper(),


        # ====================================================
        # SMARTSERVER PLATFORM COMMISSION
        # ====================================================

        "DEFAULT_COMMISSION_PERCENT": env_float(
            "DEFAULT_COMMISSION_PERCENT",
            10.0
        ),


        # ====================================================
        # RESTAURANT SETTINGS
        # ====================================================

        "MIN_ARRIVAL_GRACE_MINUTES": env_int(
            "MIN_ARRIVAL_GRACE_MINUTES",
            10
        ),


        # ====================================================
        # RESTAURANT SETTLEMENT
        # ====================================================

        "SETTLEMENT_DELAY_DAYS": env_int(
            "SETTLEMENT_DELAY_DAYS",
            1
        ),


        # ====================================================
        # OPTIONAL REDIS
        # ====================================================

        "REDIS_URL": env_string(
            "REDIS_URL"
        )
    }