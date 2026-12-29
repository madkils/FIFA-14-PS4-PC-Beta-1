#!/usr/bin/env bash
# fifa14 online: generate our private server's CA + redirector certificate.
# The CA copies EA's OTG3 identity (so the game, after fifa14_online_patch.py swaps EA's CA key
# for ours, trusts a certificate we issue). Run from this folder. Needs openssl.
#   WIP: the game still rejects the cert; the exact field/format it checks is being diagnosed.
set -e
OSSL=${OSSL:-openssl}
# our CA: RSA-1024, exponent 3 (same as EA's OTG3), identity = OTG3's (no State field)
$OSSL genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:1024 -pkeyopt rsa_keygen_pubexp:3 -out ca_key.pem
printf '[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=v\n[dn]\nC=US\nL=Redwood City\nO=Electronic Arts, Inc.\nOU=Online Technology Group\nCN=OTG3 Certificate Authority\n[v]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n' > ca.cnf
$OSSL req -x509 -new -key ca_key.pem -sha256 -days 7300 -out ca_cert.pem -config ca.cnf
$OSSL rsa -in ca_key.pem -noout -modulus | sed 's/Modulus=//' | python -c "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read().strip()))" > our_ca_modulus.bin
# our redirector leaf, issued by the CA
$OSSL genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out leaf_key.pem
printf '[req]\ndistinguished_name=dn\nprompt=no\nreq_extensions=v\n[dn]\nCN=gosredirector.ea.com\n[v]\nsubjectAltName=DNS:gosredirector.ea.com,DNS:gosredirector.online.ea.com,DNS:gosredirector.stest.ea.com,DNS:*.ea.com,DNS:*.easports.com,DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' > leaf.cnf
$OSSL req -new -key leaf_key.pem -out leaf.csr -config leaf.cnf
$OSSL x509 -req -in leaf.csr -CA ca_cert.pem -CAkey ca_key.pem -CAcreateserial -days 7300 -sha1 -extfile leaf.cnf -extensions v -out leaf_cert.pem
cat leaf_cert.pem ca_cert.pem > server_chain.pem
echo "done. our_ca_modulus.bin -> patch into the game with scripts/fifa14_online_patch.py"
