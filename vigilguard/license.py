"""License verification with device-bound activation.

Two-stage licensing:
1. Purchase → license token (Ed25519 signed, from evey-pay CF Worker)
2. First run → activate device (POST fingerprint to server → get activation token)
3. Subsequent runs → verify activation token offline (check fingerprint matches)

The CF Worker signs tokens with a private key.
This module verifies them with the embedded public key.
No network call needed after activation — offline forever.

Token format: base64url(payload_json).base64url(signature)

Security:
- Private key never leaves the CF Worker
- Public key is safe to embed (can verify, cannot forge)
- Device fingerprint = SHA-256(machine_id + mac_address)
- Activation token is device-bound — sharing won't help
"""

import base64
import hashlib
import json
import platform
import time
import uuid
from pathlib import Path

# Ed25519 public key — safe to distribute, cannot sign with this
PUBLIC_KEY_B64 = "Cp7mjeUMzlcw5oVDkMBgaO1MHF/bm/GLYKcKvtgwERY="

LICENSE_DIR = Path.home() / ".vigilguard"
LICENSE_FILE = LICENSE_DIR / "license"
ACTIVATION_FILE = LICENSE_DIR / "activation"

ACTIVATION_URL = "https://shop.evey.cc"
GRACE_RUNS = 5
GRACE_FILE = LICENSE_DIR / ".grace_count"


# ═══════════════════════════════════════
# DEVICE FINGERPRINT
# ═══════════════════════════════════════

def get_device_fingerprint() -> str:
    """Generate a stable device fingerprint from hardware identifiers.

    Uses: OS machine ID (primary) + MAC address (secondary)
    Result: SHA-256 hex hash (64 chars, deterministic per machine)
    """
    parts = []

    # 1. OS machine ID (most stable identifier)
    machine_id = _get_machine_id()
    if machine_id:
        parts.append(machine_id)

    # 2. MAC address (fallback/supplement)
    try:
        mac = uuid.getnode()
        if mac and mac != uuid.getnode():  # sanity check
            parts.append(str(mac))
        else:
            parts.append(str(mac))
    except Exception:
        pass

    # 3. Platform info (extra entropy)
    parts.append(platform.node())

    combined = "|".join(parts)
    return hashlib.sha256(combined.encode()).hexdigest()


def _get_machine_id() -> str:
    """Get the OS machine ID (stable across reboots)."""
    # Linux: /etc/machine-id
    try:
        mid = Path("/etc/machine-id").read_text().strip()
        if mid:
            return mid
    except (FileNotFoundError, PermissionError):
        pass

    # macOS: IOPlatformUUID
    try:
        import subprocess
        result = subprocess.run(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True, text=True, timeout=5
        )
        for line in result.stdout.split("\n"):
            if "IOPlatformUUID" in line:
                return line.split('"')[-2]
    except Exception:
        pass

    # Windows: MachineGuid from registry
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography"
        )
        value, _ = winreg.QueryValueEx(key, "MachineGuid")
        return value
    except Exception:
        pass

    return ""


def get_device_name() -> str:
    """Human-readable device identifier."""
    return f"{platform.node()} ({platform.system()} {platform.machine()})"


# ═══════════════════════════════════════
# CRYPTO
# ═══════════════════════════════════════

def _b64url_decode(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/")
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.b64decode(s)


def _verify_ed25519(message: bytes, signature: bytes, public_key_bytes: bytes) -> bool:
    """Verify Ed25519 signature. Uses cryptography lib if available, else nacl."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        key.verify(signature, message)
        return True
    except ImportError:
        pass
    try:
        from nacl.signing import VerifyKey
        vk = VerifyKey(public_key_bytes)
        vk.verify(message, signature)
        return True
    except ImportError:
        pass
    print("Error: install 'cryptography' or 'PyNaCl' for license verification.")
    print("  pip install cryptography")
    return False


def _ed25519_available() -> bool:
    """True if one of the libraries _verify_ed25519 uses can be imported."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: F401
        return True
    except ImportError:
        pass
    try:
        from nacl.signing import VerifyKey  # noqa: F401
        return True
    except ImportError:
        return False


def verify_token(token: str) -> dict | None:
    """Verify a signed license token. Returns payload dict or None."""
    try:
        parts = token.strip().split(".")
        if len(parts) != 2:
            return None
        payload_bytes = _b64url_decode(parts[0])
        signature = _b64url_decode(parts[1])
        public_key = base64.b64decode(PUBLIC_KEY_B64)
        if not _verify_ed25519(payload_bytes, signature, public_key):
            return None
        payload = json.loads(payload_bytes)
        expires = payload.get("expires_at")
        if expires and time.time() > expires:
            return None
        return payload
    except Exception:
        return None


# ═══════════════════════════════════════
# ACTIVATION
# ═══════════════════════════════════════

def activate_device(license_token: str) -> dict | None:
    """Activate this device with the license server.

    POST license_token + device fingerprint → get device-bound activation token.
    Returns activation data or None on failure.
    """
    import urllib.request
    import urllib.error

    fingerprint = get_device_fingerprint()
    device_name = get_device_name()

    payload = json.dumps({
        "license_token": license_token,
        "device_fingerprint": fingerprint,
        "device_name": device_name,
    }).encode()

    try:
        req = urllib.request.Request(
            f"{ACTIVATION_URL}/activate",
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "VigilGuard/0.1"},
        )
        resp = urllib.request.urlopen(req, timeout=15)
        data = json.loads(resp.read())

        if data.get("status") in ("activated", "already_activated"):
            # Save activation token locally
            LICENSE_DIR.mkdir(parents=True, exist_ok=True)
            ACTIVATION_FILE.write_text(data["activation_token"])
            LICENSE_FILE.write_text(license_token)
            return data

        return None
    except Exception as e:
        print(f"Activation failed: {e}")
        return None


def deactivate_device(license_token: str) -> bool:
    """Deactivate this device from the license."""
    import urllib.request

    fingerprint = get_device_fingerprint()
    payload = json.dumps({
        "license_token": license_token,
        "device_fingerprint": fingerprint,
    }).encode()

    try:
        req = urllib.request.Request(
            f"{ACTIVATION_URL}/deactivate",
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "VigilGuard/0.1"},
        )
        resp = urllib.request.urlopen(req, timeout=15)
        data = json.loads(resp.read())
        if data.get("status") == "deactivated":
            ACTIVATION_FILE.unlink(missing_ok=True)
            LICENSE_FILE.unlink(missing_ok=True)
            return True
    except Exception as e:
        print(f"Deactivation failed: {e}")
    return False


def check_activation() -> dict | None:
    """Check if this device has a valid activation.

    Verifies the stored activation token matches this device's fingerprint.
    Returns payload dict if valid, None if not.
    """
    if not ACTIVATION_FILE.exists():
        return None

    token = ACTIVATION_FILE.read_text().strip()
    payload = verify_token(token)
    if not payload:
        return None

    # Verify fingerprint matches this device
    stored_fp = payload.get("fingerprint", "")
    current_fp = get_device_fingerprint()
    if stored_fp != current_fp:
        # Activation token is for a different device
        return None

    return payload


# ═══════════════════════════════════════
# GRACE PERIOD
# ═══════════════════════════════════════

def _get_grace_count() -> int:
    try:
        return int(GRACE_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return 0


def _increment_grace() -> int:
    count = _get_grace_count() + 1
    LICENSE_DIR.mkdir(parents=True, exist_ok=True)
    GRACE_FILE.write_text(str(count))
    return count


# ═══════════════════════════════════════
# PUBLIC API
# ═══════════════════════════════════════

def is_product_licensed(product: str) -> bool:
    """Check if a specific product is licensed and activated on this device."""
    # 1. Check device activation (strongest)
    activation = check_activation()
    if activation:
        products = activation.get("products", [])
        if "*" in products or product in products:
            return True

    # 2. Check raw license token (legacy / grace mode)
    if LICENSE_FILE.exists():
        token = LICENSE_FILE.read_text().strip()
        payload = verify_token(token)
        if payload:
            products = payload.get("products", [])
            if "*" in products or product in products:
                # Has valid license but not activated on this device
                # Allow with grace period
                grace = _get_grace_count()
                if grace < GRACE_RUNS:
                    _increment_grace()
                    remaining = GRACE_RUNS - grace - 1
                    if remaining > 0:
                        print(f"Note: {remaining} grace runs remaining. Activate with: vigilguard activate")
                    else:
                        print("Warning: Last grace run. Activate with: vigilguard activate")
                    return True
                print("Grace period expired. Activate this device:")
                print(f"  vigilguard activate")
                return False

    return False


def activate(token: str) -> bool:
    """Validate, save, and activate a license token on this device."""
    payload = verify_token(token)
    if not payload:
        return False

    # Save the license token
    LICENSE_DIR.mkdir(parents=True, exist_ok=True)
    LICENSE_FILE.write_text(token)

    # Try to activate the device online
    result = activate_device(token)
    if result:
        print(f"Device activated. ({result.get('devices_used', '?')}/{result.get('devices_max', '?')} devices used)")
        return True

    # If activation fails (offline), allow grace period
    print("Could not reach activation server. License saved locally.")
    print(f"You have {GRACE_RUNS} grace runs before activation is required.")
    return True


def prompt_activation(product: str) -> bool:
    """Prompt user to enter and activate a license token."""
    if not _ed25519_available():
        # No token can be verified without one of these, so "Invalid token" would be untrue.
        raise SystemExit(
            f"{product} cannot verify license tokens: neither 'cryptography' nor 'PyNaCl' is installed.\n"
            "Install one and run the command again:  pip install cryptography"
        )
    print(f"{product} requires a license.")
    print("Purchase at: https://evey.cc/shop")
    print()
    print("IMPORTANT: Your license token is shown ONCE at purchase.")
    print("           Make sure you saved it.")
    print()
    token = input("Paste license token: ").strip()
    if not token:
        return False

    if activate(token):
        if is_product_licensed(product):
            print("License activated and verified.")
            return True
        else:
            print(f"License valid but does not include '{product}'.")
            print("Upgrade your tier at https://evey.cc/shop")
            ACTIVATION_FILE.unlink(missing_ok=True)
            LICENSE_FILE.unlink(missing_ok=True)
            return False

    print("Invalid token. Check that you copied the full string.")
    return False
