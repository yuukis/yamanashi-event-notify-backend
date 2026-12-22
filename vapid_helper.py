import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def generate_vapid_keypair():
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_bytes = private_key.private_numbers().private_value.to_bytes(32, "big")
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint
    )

    return {
        'private_key': base64.urlsafe_b64encode(private_bytes).strip(b"="),
        'public_key': base64.urlsafe_b64encode(public_bytes).strip(b"=")
    }


if __name__ == '__main__':
    keys = generate_vapid_keypair()
    print(f"VAPID_PRIVATE_KEY={keys['private_key'].decode()}")
    print(f"VAPID_PUBLIC_KEY={keys['public_key'].decode()}")
