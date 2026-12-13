import { useAuth } from '../../contexts/AuthContext';
import { useBackendOnline } from '../../hooks/useBackendOnline';
import { Badge } from '../ui/Badge';
import { Menu } from '../ui/icons';

interface TopbarProps {
  onMenuClick: () => void;
}

export function Topbar({ onMenuClick }: TopbarProps) {
  const { signOut } = useAuth();
  const online = useBackendOnline();

  return (
    <header className="flex h-16 items-center gap-3 border-b border-border bg-surface px-4 md:px-6">
      <button
        type="button"
        onClick={onMenuClick}
        aria-label="Abrir Menu"
        className="rounded-md p-2 text-slate-600 hover:bg-slate-100 md:hidden"
      >
        <Menu className="h-6 w-6" />
      </button>
      <span className="text-sm font-medium text-muted">Console de Gestão</span>
      <div className="ml-auto flex items-center gap-3">
        {/*
          Região viva sempre montada: um `role="status"` inserido no DOM já
          com conteúdo não é anunciado de forma confiável por leitores de
          tela. Mantemos o contêiner vivo e só alternamos o badge dentro dele.
        */}
        <span role="status" aria-live="polite">
          {!online && <Badge color="red">Offline</Badge>}
        </span>
        <button
          type="button"
          onClick={signOut}
          className="rounded-md border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-600 transition hover:bg-slate-100"
        >
          Sair
        </button>
      </div>
    </header>
  );
}
