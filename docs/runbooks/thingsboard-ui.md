# Integração ThingsBoard pela UI do LINX

O fluxo outbound anterior foi removido. O card **Integração ThingsBoard** da
aplicação não solicita URL nem tokens e não exibe histórico de envios.

## Ações disponíveis

1. Abra a aplicação → aba **Integrações**.
2. No card **Integração ThingsBoard**, clique em **Conectar ThingsBoard** para
   criar o shell da integração (`kind = thingsboard`).
3. **Desabilitar** (com confirmação) e **Habilitar** alternam o estado da
   integração.
4. **Excluir** remove o registro da integração após confirmação.

## Diagnóstico

- Integrações criadas antes da limpeza aparecem desabilitadas e sem
  configuração, pois seus dados antigos foram limpos pela migration.
- Não há envio de telemetria ao ThingsBoard enquanto o novo endpoint de
  leitura não for disponibilizado nas próximas entregas.
