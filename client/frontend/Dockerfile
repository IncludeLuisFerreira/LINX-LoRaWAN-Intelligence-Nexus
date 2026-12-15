FROM node:22-alpine AS build
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .

# A API é consumida em same-origin (/api/v1) e o nginx faz proxy para o backend.
ARG VITE_API_URL=/api/v1
# Mocks (MSW) são opt-in: desligados por padrão para não vazar dados fake no deploy.
ARG VITE_ENABLE_MOCKS=false
# Auth0 (issue #370). Vite inlineia em build time; a imagem publicada precisa
# receber estes ARG por ambiente (compose/workflow). Sem eles o login aborta
# com "Auth0 não configurado" em vez de gerar token opaco.
ARG VITE_AUTH0_DOMAIN=
ARG VITE_AUTH0_CLIENT_ID=
ARG VITE_AUTH0_AUDIENCE=
ARG VITE_AUTH0_SCOPE=openid profile email
ARG VITE_AUTH_FAKE=false
# Login local de desenvolvimento (sem Auth0/Cognito). Build-time; deve ser
# false em qualquer build publicado. Não depende de mocks (MSW).
ARG VITE_DEV_LOGIN=false
# Em publish/release use true: falha o build se o bundle sair sem Auth0.
ARG REQUIRE_AUTH0_CONFIG=false
# Status do Sistema (#102): /health por serviço. O SaaS usa /health (mesma
# origem); agente/ChirpStack ficam vazios ("Não configurado") até serem
# apontados por ambiente.
ARG VITE_HEALTH_SAAS_URL=/health
ARG VITE_HEALTH_AGENT_URL=
ARG VITE_HEALTH_CHIRPSTACK_URL=
ENV VITE_API_URL=$VITE_API_URL
ENV VITE_ENABLE_MOCKS=$VITE_ENABLE_MOCKS
ENV VITE_AUTH0_DOMAIN=$VITE_AUTH0_DOMAIN
ENV VITE_AUTH0_CLIENT_ID=$VITE_AUTH0_CLIENT_ID
ENV VITE_AUTH0_AUDIENCE=$VITE_AUTH0_AUDIENCE
ENV VITE_AUTH0_SCOPE=$VITE_AUTH0_SCOPE
ENV VITE_AUTH_FAKE=$VITE_AUTH_FAKE
ENV VITE_DEV_LOGIN=$VITE_DEV_LOGIN
ENV REQUIRE_AUTH0_CONFIG=$REQUIRE_AUTH0_CONFIG
ENV VITE_HEALTH_SAAS_URL=$VITE_HEALTH_SAAS_URL
ENV VITE_HEALTH_AGENT_URL=$VITE_HEALTH_AGENT_URL
ENV VITE_HEALTH_CHIRPSTACK_URL=$VITE_HEALTH_CHIRPSTACK_URL

RUN npm run build && sh scripts/check-auth0-bundle.sh dist

FROM nginx:alpine

# O entrypoint do nginx substitui ${BACKEND_URL} no template via envsubst.
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

# Destino do proxy /api/. O default mantém o nginx de pé em execução isolada;
# em compose use o nome do serviço (ex.: -e BACKEND_URL=http://identity_api:8000).
ENV BACKEND_URL=http://127.0.0.1:8000

# Destino do proxy /ws/ (WebSocket de telemetria).
ENV WS_BACKEND_URL=http://127.0.0.1:8000

# Destino do proxy /ext/ (endpoint externo do telemetry_edge do tenant).
ENV EXT_BACKEND_URL=http://127.0.0.1:8000/api/v1/ext/v1/

# Origem do Auth0 liberada na CSP (connect-src). O default cobre qualquer
# tenant Auth0; sobrescreva com o domínio exato (ou custom domain) do ambiente.
ARG AUTH0_CSP_DOMAIN=*.auth0.com
ENV AUTH0_DOMAIN=$AUTH0_CSP_DOMAIN

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
