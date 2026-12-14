import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';

function initials(email: string | null): string {
  if (!email) return '?';
  return email.slice(0, 1).toUpperCase();
}

export function UserMenu() {
  const { email, signOut } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const go = (path: string) => {
    setOpen(false);
    navigate(path);
  };

  const handleSignOut = () => {
    setOpen(false);
    signOut();
  };

  return (
    <div ref={containerRef} className="relative">
      {open && (
        <div className="absolute bottom-full left-0 mb-2 w-52 overflow-hidden rounded-lg border border-border bg-white shadow-lg">
          <button
            type="button"
            className="block w-full px-4 py-2 text-left text-sm text-slate-700 hover:bg-slate-100"
            onClick={() => go('/profile')}
          >
            Geral
          </button>
          <button
            type="button"
            className="block w-full px-4 py-2 text-left text-sm text-slate-700 hover:bg-slate-100"
            onClick={() => go('/profile?tab=plano')}
          >
            Plano
          </button>
          <button
            type="button"
            className="block w-full border-t border-border px-4 py-2 text-left text-sm text-red-600 hover:bg-red-50"
            onClick={handleSignOut}
          >
            Sair
          </button>
        </div>
      )}

      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-label="Menu do usuário"
        aria-haspopup="menu"
        aria-expanded={open}
        className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left hover:bg-slate-100"
      >
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-primary-500 text-sm font-bold text-white">
          {initials(email)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-slate-700">
            {email ?? 'Conta'}
          </span>
          <span className="block text-xs text-muted">Minha conta</span>
        </span>
      </button>
    </div>
  );
}
