export const PAGE_SIZE = 100;

/**
 * Teto de páginas por listagem. Evita loop infinito quando o backend ignora
 * `skip` ou devolve sempre uma página cheia.
 */
export const MAX_PAGES = 100;

export interface FetchAllPagesOptions {
  pageSize?: number;
  maxPages?: number;
}

/**
 * Busca todas as páginas de uma listagem paginada por skip/limit.
 *
 * Guardas defensivas:
 * - resposta 200 que não seja array (ex.: `index.html` por proxy mal
 *   configurado) falha em vez de estourar em `spread`;
 * - página repetida indica backend ignorando `skip` e é abortada;
 * - número de páginas é limitado por `maxPages`.
 */
export async function fetchAllPages<T>(
  fetchPage: (skip: number, limit: number) => Promise<T[]>,
  options: FetchAllPagesOptions = {},
): Promise<T[]> {
  const pageSize = options.pageSize ?? PAGE_SIZE;
  const maxPages = options.maxPages ?? MAX_PAGES;
  const items: T[] = [];
  let previousSignature = '';
  let hasPrevious = false;

  for (let page = 0; page < maxPages; page += 1) {
    const skip = page * pageSize;
    const data = await fetchPage(skip, pageSize);

    if (!Array.isArray(data)) {
      throw new Error('Resposta inválida: esperado um array paginado.');
    }
    if (data.length === 0) return items;

    const signature = JSON.stringify(data);
    if (hasPrevious && signature === previousSignature) {
      throw new Error('Paginação inválida: o servidor repetiu a mesma página.');
    }
    previousSignature = signature;
    hasPrevious = true;

    items.push(...data);
    if (data.length < pageSize) return items;
  }

  throw new Error(
    `Paginação excedeu o limite de ${maxPages} páginas (${maxPages * pageSize} itens).`,
  );
}
