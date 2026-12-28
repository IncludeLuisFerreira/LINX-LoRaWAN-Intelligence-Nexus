# Secret TLS do Mosquitto no K3s (#441)

Gere os certificados com `MQTT_TLS_HOST=mosquitto.linx.svc.cluster.local infra/scripts/gen-mosquitto-certs.sh`
e crie o Secret (nunca versione chaves reais):

```bash
kubectl -n linx create secret generic mosquitto-tls \
  --from-file=ca.crt=infra/configuration/mosquitto/certs/ca.crt \
  --from-file=server.crt=infra/configuration/mosquitto/certs/server.crt \
  --from-file=server.key=infra/configuration/mosquitto/certs/server.key
```

O Secret é montado com `defaultMode: 0440` e `fsGroup: 1883`; só o Mosquitto
monta `server.key`. Os clientes montam apenas `ca.crt`.
