# Design: decodificar payload de downlink uma única vez

**Data:** 2026-12-06  
**Issue:** [#356](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/356)  
**Contexto:** follow-up da issue #91

## Contexto e objetivo

`DownlinkCreate` decodifica `payload` em `_validate_payload` para validar o
conteúdo e volta a decodificá-lo em `decoded_payload()`, chamado pela rota de
downlinks. O objetivo é reutilizar os bytes obtidos durante a validação e
garantir um único ponto de decodificação.

## Escopo

- Alterar `linx_core/services/control_api/src/control_api/schemas.py`.
- Adicionar testes focados em `linx_core/services/control_api/tests/test_schemas.py`.
- Manter a rota, o formato de entrada JSON e a assinatura de
  `decoded_payload()` inalterados.

Não fazem parte desta alteração mudanças de autenticação, autorização,
ChirpStack, contrato HTTP ou política de payload.

## Design

Um helper privado `_decode_downlink_payload(value: str) -> bytes` realiza a
decodificação estrita com `base64.b64decode(value, validate=True)` e aplica
as mesmas validações: entrada inválida, resultado vazio ou mais de 242 bytes
devem continuar produzindo erro de validação e resposta HTTP 422.

Um `model_validator` de pós-validação chama o helper uma vez e armazena os
bytes num `PrivateAttr` de `DownlinkCreate`. `decoded_payload()` retorna esse
cache sem decodificar novamente. A rota continua consumindo o método
existente; nenhuma mudança no fluxo HTTP é necessária.

## Testes

- Espionar `base64.b64decode`, criar um `DownlinkCreate` válido e chamar
  `decoded_payload()`; confirmar os bytes corretos e exatamente uma chamada.
- Confirmar rejeição de base64 inválido, whitespace, payload vazio e payload
  decodificado acima de 242 bytes.
- Executar os testes do schema e os testes da rota de downlinks para
  verificar que a resposta 422 e o enqueue válido permanecem intactos.

## Critérios de aceite

- Há um único ponto de chamada a `base64.b64decode` no fluxo de
  `DownlinkCreate`.
- `decoded_payload()` retorna os bytes validados sem nova decodificação.
- Base64 inválido, payload vazio e payload acima de 242 bytes continuam
  rejeitados com HTTP 422.
- O contrato público e o comportamento de enqueue permanecem inalterados.
