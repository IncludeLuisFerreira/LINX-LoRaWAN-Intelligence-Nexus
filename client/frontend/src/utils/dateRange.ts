export interface ResolvedDateRange {
  from?: string;
  to?: string;
  error?: string;
}

const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

/**
 * Converte um `yyyy-mm-dd` de um input de data em ISO, ancorado no início ou
 * fim do dia **local** do navegador (o mesmo dia que o operador selecionou).
 * Datas impossíveis (ex.: `2026-02-31`) são rejeitadas em vez de normalizadas
 * silenciosamente para outro mês.
 */
function parseDay(date: string, endOfDay: boolean): string | undefined {
  if (!DATE_PATTERN.test(date)) return undefined;
  const [year, month, day] = date.split('-').map(Number);
  const parsed = endOfDay
    ? new Date(year, month - 1, day, 23, 59, 59, 999)
    : new Date(year, month - 1, day, 0, 0, 0, 0);
  if (
    parsed.getFullYear() !== year ||
    parsed.getMonth() !== month - 1 ||
    parsed.getDate() !== day
  ) {
    return undefined;
  }
  return parsed.toISOString();
}

export function startOfDayIso(date: string): string | undefined {
  return date ? parseDay(date, false) : undefined;
}

export function endOfDayIso(date: string): string | undefined {
  return date ? parseDay(date, true) : undefined;
}

/**
 * Resolve o intervalo dos filtros "De"/"Até" para ISO e valida a ordem.
 * Datas vazias significam limite aberto.
 */
export function resolveDateRange(from: string, to: string): ResolvedDateRange {
  const fromIso = startOfDayIso(from);
  const toIso = endOfDayIso(to);

  if (from && !fromIso) {
    return { to: toIso, error: 'Data inicial inválida.' };
  }
  if (to && !toIso) {
    return { from: fromIso, error: 'Data final inválida.' };
  }
  if (fromIso && toIso && Date.parse(fromIso) > Date.parse(toIso)) {
    return {
      from: fromIso,
      to: toIso,
      error: 'A data inicial não pode ser posterior à data final.',
    };
  }
  return { from: fromIso, to: toIso };
}
