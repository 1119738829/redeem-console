import argparse, base64, json, os, sys, time
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

TOOLS = os.path.dirname(os.path.abspath(__file__))
KV_JSON = os.path.join(TOOLS, 'kv_extract.json')
URL = 'https://asc-appservice-01.asus.com:8020/api/Redemption/Event/ActivityList'
PROXY = {'http': 'http://127.0.0.1:7897', 'https': 'http://127.0.0.1:7897'}

def kv_get(kv_key, app_name, secret_b64):
    h = sum(ord(c) for c in app_name) % 8
    s = kv_key[h]
    pos = h
    for i in range(14, 0, -1):
        pos += i
        s += kv_key[pos]
    s += kv_key[pos + 1]
    raw = s.encode('utf-8')
    iv = bytearray(16)
    if len(raw) >= 16:
        iv[:] = raw[:16]
    else:
        for i in range(16):
            iv[i] = raw[i % len(raw)]
    key = bytes(iv[(31 - j) % 16] for j in range(32))
    ct = base64.b64decode(secret_b64)
    dec = Cipher(algorithms.AES(key), modes.CBC(bytes(iv))).decryptor()
    pt = dec.update(ct) + dec.finalize()
    pt = pt[:-pt[-1]]
    obj = json.loads(pt.decode('utf-8'))
    return obj['Id'], obj['Key']

def rsa_from_xml(xml):
    import re
    m = re.search(r'<Modulus>([^<]+)</Modulus>', xml)
    e = re.search(r'<Exponent>([^<]+)</Exponent>', xml)
    n = int.from_bytes(base64.b64decode(m.group(1)), 'big')
    ee = int.from_bytes(base64.b64decode(e.group(1)), 'big')
    return rsa.RSAPublicNumbers(ee, n).public_key()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sn', required=True)
    ap.add_argument('--model', default='')
    ap.add_argument('--url', default=URL)
    ap.add_argument('--proxy', default='http://127.0.0.1:7897')
    a = ap.parse_args()
    cfg = json.load(open(KV_JSON, encoding='utf-8'))
    user, pw = kv_get(cfg['kvbox_key'], 'CommonValidate', cfg['commonvalidate_secret'])
    aes_key = os.urandom(32)
    nonce = os.urandom(12)
    plain = json.dumps({'SN': a.sn, 'Model': a.model, 'Project': 'MyASUS'}, separators=(',', ':'))
    out = AESGCM(aes_key).encrypt(nonce, plain.encode(), None)
    ct, tag = out[:-16], out[-16:]
    pub = rsa_from_xml(cfg['commonvalidate_rsa'])
    data = base64.b64encode(pub.encrypt(base64.b64encode(aes_key), padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
    body = {'Content': base64.b64encode(ct).decode(), 'Data': data, 'Nonce': base64.b64encode(nonce).decode(), 'Tag': base64.b64encode(tag).decode(), 'Timestamp': int(time.time())}
    headers = {'Authorization': 'basic ' + base64.b64encode((user + ':' + pw).encode('iso-8859-1')).decode(), 'X-AST-Crypto-Version': '2', 'Content-Type': 'application/json'}
    proxies = {'http': a.proxy, 'https': a.proxy} if a.proxy else None
    print('REQUEST sn=%r model=%r' % (a.sn, a.model))
    try:
        r = requests.post(a.url, json=body, headers=headers, proxies=proxies, timeout=30)
    except Exception as e:
        print('request error:', repr(e)); return 3
    print('HTTP', r.status_code)
    print('raw:', r.text[:600])
    try:
        j = r.json()
        if all(k in j for k in ('Content','Nonce','Tag')):
            c = base64.b64decode(j['Content']); n = base64.b64decode(j['Nonce']); t = base64.b64decode(j['Tag'])
            dec = AESGCM(aes_key).decrypt(n, c + t, None)
            obj = json.loads(dec.decode('utf-8'))
            print('DECRYPTED:', json.dumps(obj, ensure_ascii=False)[:3000])
            ev = obj.get('Events') or []
            print('SUMMARY: Result=%r SN=%r Location=%r EventKeys=%r' % (obj.get('Result'), obj.get('SN'), obj.get('Location'), [e.get('EventKey') for e in ev]))
    except Exception as e:
        print('decrypt failed:', repr(e))
    return 0

if __name__ == '__main__':
    sys.exit(main())
