# Progresso — LINX

> Acompanhamento do desenvolvimento. Checkbox marcado = issue fechada.

## Sprint 1 — Fundação e Contratos

- [x] [#1 feat(frontend): scaffold React + Vite + TypeScript + TailwindCSS](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/1)
- [x] [#2 chore(frontend): configure ESLint + Prettier + husky pre-commit](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/2)
- [x] [#3 feat(frontend): routing structure (login, tenants, apps, devices, dashboard)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/3)
- [x] [#4 feat(frontend): responsive layout shell (Sidebar + AppBar + ContentArea)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/4)
- [x] [#5 feat(frontend): login screen with local auth mock](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/5)
- [x] [#6 feat(frontend): axios instance with baseURL and JWT interceptors](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/6)
- [x] [#7 feat(frontend): openapi-stub.yaml with expected REST contracts](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/7)
- [x] [#8 feat(backend): scaffold FastAPI + Poetry project](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/8)
- [x] [#9 feat(devops): docker-compose.base.yml (PostgreSQL 15, Redis 7, Mosquitto)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/9)
- [x] [#10 feat(backend): SQLAlchemy models (tenant, application, user, tenant_user)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/10)
- [x] [#11 feat(backend): initial Alembic migration for 4 tables](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/11)
- [x] [#12 feat(backend): CRUD REST for tenants /api/v1/tenant](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/12)
- [x] [#13 feat(backend): CRUD REST for applications linked to tenant](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/13)
- [x] [#14 ci(devops): GitHub Actions (black, flake8, mypy, pytest >=70%)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/14)
- [x] [#15 feat(backend): deliver OpenAPI stub for frontend](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/15)
- [x] [#16 feat(backend): scaffold middleware/services/client_agent and client](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/16)
- [x] [#17 feat(backend): TimescaleDB schema with telemetry hypertable](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/17)
- [x] [#18 feat(backend): basic MQTT consumer for uplink events](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/18)
- [x] [#19 feat(backend): define proto/linx_agent.proto (AgentBridge)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/19)
- [x] [#20 feat(backend): generate Python gRPC stubs](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/20)
- [x] [#21 feat(devops): multi-stage Dockerfile for middleware/services/client_agent](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/21)
- [x] [#22 feat(devops): tenant docker-compose (tenant_app + timescaledb)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/22) (substituído por `telemetry_consumer` + `timescaledb`, #192)

## Sprint 2 — Dois Serviços na AWS com gRPC

- [x] [#23 feat(frontend): tenant registration screen consuming POST /api/v1/tenant](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/23)
- [x] [#24 feat(frontend): application registration screen with tenant select](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/24)
- [x] [#25 feat(devops): frontend Dockerfile (nginx alpine serving static build)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/25)
- [x] [#26 feat(devops): deploy-frontend.sh (build → push → deploy EC2/S3+CloudFront)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/26)
- [x] [#27 feat(devops): nginx local routing /api/* → Linx Core AWS](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/27)
- [x] [#28 feat(backend): gRPC server with GetAppConfig](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/28)
- [x] [#29 feat(backend): GET /health (DB + gRPC server status)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/29)
- [x] [#30 feat(devops): deploy Linx Core on EC2 t3.small (Docker Compose)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/30)
- [x] [#31 feat(devops): AWS Security Group (8000, 50051, 22)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/31)
- [x] [#32 feat(devops): nginx with TLS (Let's Encrypt / self-signed dev)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/32)
- [x] [#33 feat(backend): device_routes table (dev_eui, app_id, agent_endpoint)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/33) (tabela removida na #236)
- [x] [#34 feat(backend): gRPC client do middleware + resolução de config por tenant (GetAppConfig)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/34)
- [x] [#35 feat(backend): POST /ingest (validate schema, persist TimescaleDB)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/35) (removido; ingestão via AMQP, #192)
- [x] [#36 feat(backend): pipeline Mosquitto → routing (MQTT consumer) → exchange RabbitMQ](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/36) (consumidor entregue em #192)
- [x] [#37 feat(devops): deploy Client Agent on second EC2 (or port 8001)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/37)
- [x] [#38 feat(backend): log AppConfig received via gRPC (proof of communication)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/38)
- [x] [#39 docs(backend): README with curl for create tenant + ingest telemetry](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/39)

## Sprint 3 — ChirpStack, Uplink Ponta-a-Ponta e WebSocket

- [x] [#40 feat(frontend): QR Code reader (html5-qrcode) parsing TR005](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/40)
- [x] [#41 feat(frontend): onboarding wizard (scan → confirm → select app → submit)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/41)
- [x] [#42 feat(frontend): dashboard line chart (Recharts/Chart.js) consuming REST history](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/42)
- [x] [#43 feat(frontend): connect dashboard to Client Agent WebSocket (real-time)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/43)
- [x] [#44 feat(frontend): polling fallback GET /telemetry every 5s](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/44)
- [x] [#45 feat(backend): ChirpStack gRPC client (chirpstack-api)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/45)
- [x] [#46 feat(backend): POST /api/v1/devices (validate, save, provision ChirpStack)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/46)
- [x] [#47 feat(backend): routing service (uplink MQTT → device_routes → client agent)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/47) (superado: routing publica no RabbitMQ; `device_routes` removida na #236)
- [x] [#48 feat(devops): ChirpStack Application publishing to uplink topic](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/48)
- [x] [#49 feat(backend): parse ChirpStack v4 uplink payload](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/49)
- [x] [#50 feat(backend): normalize telemetry object to TimescaleDB record](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/50)
- [x] [#51 feat(backend): GET /api/v1/telemetry/{dev_eui} (cursor pagination)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/51)
- [x] [#52 feat(backend): WebSocket /ws/telemetry/{app_id} broadcast](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/52)
- [x] [#53 feat(devops): docker-compose with full ChirpStack v4](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/53)
- [x] [#192 feat(backend): consumidor RabbitMQ linx.telemetry (persistência idempotente, GET /telemetry e WebSocket)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/192) (entrega #51/#52)

## Sprint 4 — Multi-Tenant Real: Provisionamento Automático

- [x] [#54 feat(frontend): provisioning status indicator (PENDING→PROVISIONING→RUNNING→ERROR)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/54)
- [x] [#55 feat(frontend): polling GET /applications/{app_id}/status every 3s](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/55)
- [x] [#56 feat(frontend): devices screen (list, status, last telemetry)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/56)
- [x] [#57 feat(frontend): UUID display with copy button](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/57)
- [x] [#58 feat(backend): POST /applications/{app_id}/provision (docker-py)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/58)
- [x] [#59 feat(backend): application_instances table](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/59)
- [x] [#60 feat(backend): auto-trigger provision on app creation (BackgroundTasks)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/60)
- [x] [#61 feat(backend): GET /applications/{app_id}/status (docker inspect)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/61)
- [x] [#62 feat(backend): enforce UUID v4 on all resources](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/62)
- [x] [#63 feat(backend): update device_routes with provisioned endpoint](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/63) (obsoleta; tabela removida na #236)
- [x] [#64 feat(devops): publish client image to ECR/Docker Hub](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/64)
- [x] [#65 feat(backend): [obsoleto] Client Agent receives APP_ID and MQTT_TOPIC via env](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/65)
- [x] [#66 feat(devops): network isolation (dedicated bridge per app)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/66)
- [x] [#67 feat(backend): tenant /health (TimescaleDB + MQTT consumer)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/67)
- [x] [#68 feat(backend): isolation test script (2 apps, no data crossing)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/68)

## Sprint 5 — Autenticação, RBAC e TLS

- [x] [#69 feat(frontend): full JWT login (access in memory, refresh httpOnly cookie)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/69)
- [x] [#70 feat(frontend): AuthGuard (redirect to /login on expired token)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/70)
- [x] [#71 feat(frontend): <Can permission="device:create"> component](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/71)
- [x] [#72 feat(frontend): user management screen (list, invite, role, deactivate)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/72)
- [x] [#73 feat(devops): HTTPS on frontend deploy](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/73)
- [x] [#74 feat(backend): OAuth2 password flow (POST /auth/login JWT)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/74)
- [x] [#75 feat(backend): bcrypt password hashing (passlib rounds=12)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/75)
- [x] [#76 feat(backend): POST /auth/refresh](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/76)
- [x] [#77 feat(backend): RBAC (permissions, user_roles, require_permission middleware)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/77)
- [x] [#78 feat(devops): TLS 1.3 on all endpoints](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/78)
- [x] [#79 feat(backend): rate limiting (slowapi Redis)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/79)
- [x] [#80 feat(backend): invite user (POST /api/v1/tenant/{tenant_id}/invite)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/80)
- [x] [#81 feat(devops): Mosquitto TLS (8883, reject 1883 non-TLS)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/81)
- [x] [#82 feat(devops): mTLS gRPC between Client Agent and SaaS](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/82)
- [x] [#83 feat(backend): JWT validation middleware in Client Agent](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/83)
- [x] [#84 feat(backend): /health protected by X-Service-Token](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/84)
- [x] [#85 feat(backend): encrypt app_key at rest (AES-256-GCM)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/85)

## Sprint 6 — Motor de Regras, Downlink e Alertas

- [x] [#86 feat(frontend): rules screen (sensor_field, operator, threshold, action_type)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/86)
- [x] [#87 feat(frontend): alerts screen (table desc)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/87)
- [x] [#88 feat(frontend): send command button (downlink manual) with JSON modal](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/88)
- [x] [#89 feat(frontend): history screen with filters](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/89)
- [x] [#90 feat(backend): POST /api/v1/rules (persist + SyncRule gRPC)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/90)
- [x] [#91 feat(backend): POST /api/v1/downlinks (ChirpStack Enqueue)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/91)
- [x] [#92 feat(backend): notifications service (Telegram Bot API + SMTP)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/92)
- [x] [#93 feat(backend): alerts table](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/93)
- [x] [#94 feat(backend): rules engine (asteval, no native eval)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/94)
- [x] [#95 feat(backend): publish rule_violated via gRPC (ReportViolation)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/95)
- [x] [#96 feat(backend): downlink_queue table](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/96)
- [x] [#97 feat(backend): async worker processing downlink_queue every 30s](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/97)
- [x] [#98 feat(backend): POST /rules/sync (gRPC receive rule)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/98)

## Sprint 7 — Resiliência: Retry, Circuit Breaker e DLQ

- [x] [#99 feat(frontend): axios retry on 5xx (3 tries, backoff 1s/2s/4s)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/99)
- [x] [#100 feat(frontend): WebSocket reconnect with exponential backoff](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/100)
- [x] [#101 feat(frontend): offline mode indicator in header](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/101)
- [x] [#102 feat(frontend): system status screen (GET /health all services)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/102)
- [x] [#103 feat(backend): gRPC retry with tenacity exponential backoff](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/103)
- [x] [#104 feat(backend): circuit breaker (pybreaker) for Client Agent](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/104)
- [x] [#105 feat(backend): DLQ with Redis Streams (failed_events)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/105)
- [x] [#106 feat(backend): retry Docker provisioning (3 tries before ERROR)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/106)
- [x] [#107 feat(devops): PostgreSQL backup (pg_dump daily to S3)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/107)
- [x] [#108 feat(backend): retry MQTT publish (downlinks) → downlink_queue](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/108)
- [x] [#109 feat(devops): HEALTHCHECK in Dockerfile](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/109)
- [x] [#110 feat(backend): graceful shutdown (SIGTERM handler)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/110)
- [x] [#111 feat(backend): publish container_down if tenant unresponsive 60s](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/111)
- [x] [#112 feat(backend): MQTT consumer auto-reconnect with backoff](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/112)

## Sprint 8 — Observabilidade, Hardening e Demo Final

- [x] [#113 feat(frontend): audit logs screen](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/113)
- [x] [#114 feat(frontend): metrics dashboard (latency, active devices, alerts/hour)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/114)
- [x] [#115 feat(frontend): polish UI (skeletons, empty states, mobile)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/115)
- [x] [#116 feat(frontend): demo video (QR → telemetry → alert → downlink)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/116)
- [x] [#117 docs(frontend): DEMO_SCRIPT.md](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/117)
- [x] [#118 feat(backend): Prometheus metrics (/metrics)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/118)
- [x] [#119 feat(backend): structured JSON logs (structlog)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/119)
- [x] [#120 feat(backend): X-Correlation-ID propagation](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/120)
- [x] [#121 feat(backend): security headers (HSTS, nosniff, X-Frame-Options, CORS)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/121)
- [x] [#122 docs(backend): OpenAPI 3.0 published at /docs](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/122)
- [x] [#123 feat(devops): deploy.sh / GitHub Actions automated deploy](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/123)
- [x] [#124 feat(backend): rules engine Prometheus metrics](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/124)
- [x] [#125 feat(devops): MQTT broker monitoring](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/125)
- [x] [#126 feat(backend): load test (10k messages, latency <= 2s)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/126)
- [x] [#127 docs(backend): ARCHITECTURE.md](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/127)
- [x] [#128 docs(backend): DR.md (failover/disaster recovery)](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/128)

**Total de issues:** 129 (129 concluídas)

## Entrega 4 — status real (#339)

> **Nota (2026-12-22):** snapshot da entrega em 2026-12-06; o estado atual das
> issues está no checklist acima (todas as issues de sprint fechadas) e no GitHub.

> **Branch:** `feat/339-entrega-4` · **Commits:** `523a397`, `de3444c`, `62a7c40`
> **Deploy:** aplicado na AWS em 2026-12-06 (profile `linx-dev`, `us-east-2`):
> 19 recursos criados, 5 alterados, 0 destruídos; 3 nós K3s e workloads base
> `Ready`. ALB/mTLS opt-in não ativados. Evidências e correções operacionais em
> [`docs/entrega-4.md`](docs/entrega-4.md) §8.

| Item | O que foi entregue | Status | Issue(s) |
| --- | --- | --- | --- |
| RBAC cross-tenant | `ensure_tenant_access` com 403 para tenant sem vínculo; admin global e token de serviço com bypass; escrita de tenant exige admin, devices aceitam `is_device_admin`. | ✅ Implementado/validado localmente | #339 (relacionado: #77) |
| Claim `permissions` | Access token RS256 carrega permissões derivadas de `tenant_user` (admin global x member). | ✅ Implementado/validado localmente | #339 (relacionado: #77) |
| Membership API | CRUD administrativo de vínculos em `/api/v1/tenant/{tenant_id}/members`. | ✅ Implementado/validado localmente | #339 |
| gRPC retry/backoff | Retry próprio no `client_agent` para códigos transitórios, com full jitter. | 🟠 Parcial (implementação própria, sem `tenacity`) | #103 |
| Circuit breaker | Implementação própria `CLOSED/OPEN/HALF_OPEN` no `client_agent`. | 🟠 Parcial (implementação própria, sem `pybreaker`) | #104 |
| Retry frontend | Axios retenta somente métodos idempotentes (`GET/HEAD/OPTIONS`) em rede/5xx. | 🟠 Parcial | #99 |
| WebSocket reconnect | Backoff exponencial 1s→30s e fallback REST no dashboard. | ✅ Implementado/validado localmente (fecha após review) | #100 |
| Probes/recursos | Readiness/liveness e requests/limits em todos os workloads; liveness não depende de DB/Rabbit. | ✅ Implementado/validado localmente; requer cluster para evidência final | #339 |
| Leader election | `jobs-worker` com Lease `jobs-worker` (15s, retry 2s) e RBAC mínimo. | ✅ Implementado/validado localmente; requer cluster para failover ao vivo | #273, #339 |
| IAM/SSM/EBS/IMDSv2/K3s encryption | Role `linx-k3s-node`, token e segredos no SSM, EBS gp3 criptografado, IMDSv2 obrigatório, `--secrets-encryption`. | ✅ Aplicado e validado na AWS em 2026-12-06 | #339 |
| CloudWatch/Fluent Bit | 3 dashboards por domínio, nomes padronizados, Log Group com ambiente, consultas Logs Insights e documentação única. | 🟡 Implementado/validado localmente; apply na AWS pendente | #345 |
| ALB opt-in | Target group 30080, health `/health`, HTTP/HTTPS ACM, alarmes 5XX/unhealthy. | 🟡 Preparado; desligado por default (`enable_alb=false`) | #339 |
| mTLS gRPC opt-in | Overlay `infra/kubernetes/overlays/mtls` + script de Secret; default continua texto claro. | 🟡 Preparado; overlay não aplicado | #82, #339 |
| Docs/evidências | `docs/entrega-4.md`, `docs/devops/cloudwatch.md`, READMEs de Terraform/K8s. | ✅ Implementado | #339 |

### Issues relacionadas — status honesto

- **#99 (retry Axios):** 🟠 parcial. Só métodos idempotentes são retentados;
  `POST/PUT/PATCH/DELETE` não têm retry para evitar duplicação de efeito.
- **#100 (reconnect WebSocket):** ✅ implementado e testado localmente
  (backoff 1s→30s, timeout de 5s, fallback REST); encerrar após review/demo.
- **#103/#104 (retry/circuit breaker):** 🟠 parciais. A entrega usa
  implementação própria testada, não `tenacity`/`pybreaker`; se o critério da
  issue exigir as bibliotecas, reabrir como próximo passo.
- **#77 (RBAC granular/permissions/user_roles):** 🟠 parcial. A entrega
  implementa membership por tenant, admin do tenant e claim `permissions`, mas
  não a matriz completa de permissões por recurso nem `user_roles`.
- **#105 (DLQ):** já existente em entregas anteriores (DLQ por tenant no
  `telemetry_consumer` e DLX/DLQ nos jobs); não foi reimplementada nesta
  entrega. Validar no cluster na demo.
- **#118/#314 (métricas Prometheus):** ⛔ não feitas. Observabilidade atual é
  CloudWatch Logs + alarmes + dashboards CloudWatch; não há `/metrics` nem
  dashboard Prometheus.
- **Ambiente divergente (pendência #345):** Terraform usa `environment = "dev"`,
  mas o ConfigMap `linx-config` define `ENVIRONMENT=production`; o manifesto do
  Fluent Bit também hardcodes `/linx/dev/k3s/containers`. Alinhar em task
  separada.
- **#107/#128 (backup/DR):** ⛔ não feitos. Não há pg_dump agendado, restore
  testado ou runbook de DR.
- **#312 (HA do broker):** ⛔ não feita. RabbitMQ/Redis continuam singletons de
  laboratório.
- **#296/#297/#295 (logout/refresh hardening):** ⛔ não tratados nesta entrega.
- **#259/#258:** ⛔ não tocados.
- **#339 (guarda-chuva):** entrega documentada; `terraform apply` pendente de
  execução pelo operador.
