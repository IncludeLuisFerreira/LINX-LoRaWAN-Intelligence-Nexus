import { describe, expect, it, vi } from 'vitest';
import { fetchAllPages } from './pagination';

function page(start: number, length: number): { id: string }[] {
  return Array.from({ length }, (_, index) => ({
    id: `item-${start + index}`,
  }));
}

describe('fetchAllPages', () => {
  it('concatenates pages until a short page', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(0, 100))
      .mockResolvedValueOnce(page(100, 3));

    const items = await fetchAllPages(fetchPage);

    expect(items).toHaveLength(103);
    expect(fetchPage).toHaveBeenNthCalledWith(1, 0, 100);
    expect(fetchPage).toHaveBeenNthCalledWith(2, 100, 100);
  });

  it('stops on an empty page', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(0, 100))
      .mockResolvedValueOnce([]);

    const items = await fetchAllPages(fetchPage);

    expect(items).toHaveLength(100);
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('rejects a non-array payload', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValue(null as unknown as { id: string }[]);

    await expect(fetchAllPages(fetchPage)).rejects.toThrow(
      'Resposta inválida: esperado um array paginado.',
    );
  });

  it('aborts when the server repeats the same page', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page(0, 100));

    await expect(fetchAllPages(fetchPage, { maxPages: 5 })).rejects.toThrow(
      'Paginação inválida: o servidor repetiu a mesma página.',
    );
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('aborts when the page limit is exceeded', async () => {
    const fetchPage = vi
      .fn()
      .mockImplementation((skip: number) => Promise.resolve(page(skip, 100)));

    await expect(fetchAllPages(fetchPage, { maxPages: 2 })).rejects.toThrow(
      'Paginação excedeu o limite de 2 páginas',
    );
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });
});
