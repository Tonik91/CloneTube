import { useEffect, useRef, useState } from "react";
import { assignRole, errorMessage, getUserRole, hasStatus } from "./api";
import type { Role, User } from "./api";
import { Icon } from "./Icon";
import { PlaylistDialog } from "./PlaylistForm";

const roles: Record<Role, string> = { USER: "Пользователь", MODERATOR: "Модератор", ADMIN: "Администратор" };
const usernamePattern = /^[a-z0-9_]{3,32}$/;
const lookupDelay = 250;

function normalizeUsername(value: string) {
  return value.trim().replace(/^@/, "").toLowerCase();
}

export function AdminRoles({ account, onSessionExpired, onAccessDenied, onRoleChanged }: {
  account: User;
  onSessionExpired: () => void;
  onAccessDenied: () => void;
  onRoleChanged: () => void;
}) {
  const [query, setQuery] = useState("");
  const [currentRole, setCurrentRole] = useState<Role>();
  const [role, setRole] = useState<Role | "">("");
  const [confirm, setConfirm] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const search = useRef<AbortController>(null);
  const request = useRef<AbortController>(null);
  const timer = useRef<number | undefined>(undefined);
  const heading = useRef<HTMLHeadingElement>(null);
  const username = normalizeUsername(query);

  useEffect(() => () => {
    window.clearTimeout(timer.current);
    search.current?.abort();
    request.current?.abort();
  }, []);

  function resetResult() {
    window.clearTimeout(timer.current);
    search.current?.abort();
    search.current = null;
    setLoading(false);
    setCurrentRole(undefined);
    setRole("");
    setConfirm(false);
    setProblem("");
    setNotice("");
  }

  function roleError(error: unknown) {
    if (hasStatus(error, 401) || hasStatus(error, 403)) {
      resetResult();
      setQuery("");
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        setProblem("Недостаточно полномочий для управления ролями.");
        onAccessDenied();
      }
    } else if (hasStatus(error, 404)) {
      setCurrentRole(undefined);
      setRole("");
      setConfirm(false);
      setProblem("Пользователь с таким именем не найден.");
    } else if (hasStatus(error, 409)) {
      setProblem("Изменение роли недоступно в текущем состоянии.");
    } else {
      setProblem(errorMessage(error));
    }
  }

  async function find(target: string) {
    if (search.current || request.current) return;
    resetResult();
    if (!usernamePattern.test(target)) {
      setProblem("Введите имя из 3–32 латинских букв, цифр или знаков подчёркивания.");
      return;
    }
    const controller = new AbortController();
    search.current = controller;
    setLoading(true);
    try {
      const result = await getUserRole(target, controller.signal);
      if (!controller.signal.aborted) setCurrentRole(result.role);
    } catch (error) {
      if (!controller.signal.aborted) roleError(error);
    } finally {
      if (!controller.signal.aborted) {
        search.current = null;
        setLoading(false);
      }
    }
  }

  function changeQuery(value: string) {
    setQuery(value);
    const target = normalizeUsername(value);
    if (target === username) return;
    resetResult();
    if (usernamePattern.test(target)) {
      setLoading(true);
      timer.current = window.setTimeout(() => void find(target), lookupDelay);
    }
  }

  async function save() {
    if (!currentRole || !role || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      await assignRole(username, role, controller.signal);
      if (controller.signal.aborted) return;
      resetResult();
      onRoleChanged();
      if (username === account.username && role !== "ADMIN") {
        setQuery("");
        return;
      }
      setLoading(true);
      const result = await getUserRole(username, controller.signal);
      if (controller.signal.aborted) return;
      setCurrentRole(result.role);
      setNotice(`Роль @${username} изменена.`);
      requestAnimationFrame(() => heading.current?.focus());
    } catch (error) {
      if (!controller.signal.aborted) roleError(error);
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setLoading(false);
        setBusy(false);
      }
    }
  }

  return <section className="staff-page">
    <div className="page-heading"><h1 ref={heading} tabIndex={-1}>Пользователи и роли</h1></div>
    <form className="staff-controls" onSubmit={(event) => {
      event.preventDefault();
      void find(username);
    }}>
      <label className="field">Имя пользователя
        <input required autoCapitalize="none" autoComplete="off" spellCheck={false} maxLength={33}
          placeholder="username" disabled={busy} value={query} onChange={(event) => changeQuery(event.currentTarget.value)} />
      </label>
      <button type="submit" className="button button-subtle" disabled={busy}>
        <Icon name="search" />Найти пользователя
      </button>
    </form>
    {loading && <p className="feedback" role="status">Загружаем текущую роль…</p>}
    {notice && <p className="feedback success" role="status">{notice}</p>}
    {problem && !confirm && <p className="feedback error" role="alert">{problem}</p>}
    {currentRole && <div className="moderation-report staff-role-card">
      <h2>@{username}</h2>
      <p>Текущая роль <strong>{roles[currentRole]}</strong></p>
      <form className="staff-controls" onSubmit={(event) => {
        event.preventDefault();
        if (!role || role === currentRole) return;
        setNotice("");
        setProblem("");
        setConfirm(true);
      }}>
        <label className="field">Новая роль
          <select required disabled={busy} value={role} onChange={(event) => setRole(event.currentTarget.value as Role | "")}>
            <option value="" disabled>Выберите роль</option>
            {Object.entries(roles).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        <button type="submit" className="button button-primary" aria-haspopup="dialog"
          disabled={busy || !role || role === currentRole}>Изменить роль</button>
      </form>
    </div>}
    {confirm && currentRole && role && <PlaylistDialog title="Изменить роль?" busy={busy} onClose={() => setConfirm(false)}>
      <p>Пользователю <strong>@{username}</strong> будет назначена роль «{roles[role]}».</p>
      {problem && <p className="feedback error" role="alert">{problem}</p>}
      <div className="studio-dialog-actions">
        <button type="button" className="button button-plain" data-dialog-focus disabled={busy}
          onClick={() => setConfirm(false)}>Отмена</button>
        <button type="button" className="button button-primary" disabled={busy}
          onClick={() => void save()}>{busy ? "Сохраняем…" : "Подтвердить"}</button>
      </div>
    </PlaylistDialog>}
  </section>;
}
