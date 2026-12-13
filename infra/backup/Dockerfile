# Imagem do backup diário do PostgreSQL (issue #107).
# Build context: scripts/ (contém backup.sh); o Dockerfile fica fora do
# contexto porque o contexto precisa ser pequeno e sem material sensível.
FROM postgres:15-alpine

RUN apk add --no-cache aws-cli ca-certificates tzdata

COPY backup.sh /usr/local/bin/backup.sh
RUN chmod 0755 /usr/local/bin/backup.sh

USER postgres

ENTRYPOINT ["/usr/local/bin/backup.sh"]
