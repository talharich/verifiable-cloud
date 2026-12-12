import base64, os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from control import infra

def new_job_key(job_id):
    key = AESGCM.generate_key(bit_length=256)
    infra.r.set(f"jobkey:{job_id}", base64.b64encode(key).decode())
    return key

def key_b64(job_id):
    return infra.r.get(f"jobkey:{job_id}")

def encrypt(key, data):                 # output = 12-byte nonce + ciphertext + tag
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, None)

def decrypt(key, blob):
    return AESGCM(key).decrypt(blob[:12], blob[12:], None)

def delete_job_key(job_id):
    infra.r.delete(f"jobkey:{job_id}")
