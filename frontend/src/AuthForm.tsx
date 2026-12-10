import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, csrfToken, errorMessage, hasStatus, login, register } from "./api";
import type { User } from "./api";
import { authUrl, Link } from "./navigation";
import { accountPreferences } from "./preferenceModel";
import { preferencesStore } from "./preferences";

const hints = {
  username: "От 3 до 32 латинских букв, цифр или знаков подчёркивания.",
  email: "Например, name@example.com. До 254 символов.",
  password: "От 12 до 128 символов.",
};
type Field = keyof typeof hints;
const initialValues = { username: "", email: "", password: "" };
const emailLocal = /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$/;
const emailLabel = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;

function validEmail(value: string) {
  const [local, domain, extra] = value.split("@");
  return value.length <= 254 && local.length <= 64 && emailLocal.test(local) &&
    Boolean(domain && domain.split(".").every((label) => emailLabel.test(label))) && extra === undefined;
}

const validRegistration: Record<Field, (value: string) => boolean> = {
  username: (value) => /^[a-zA-Z0-9_]{3,32}$/.test(value.trim()),
  email: (value) => validEmail(value.trim()),
  password: (value) => [...value].length >= 12 && [...value].length <= 128,
};

const fieldErrors: Record<Field, string> = {
  username: "Проверьте длину и символы имени.",
  email: "Введите корректный адрес электронной почты.",
  password: "Проверьте длину пароля.",
};

function waitForLogin(delay: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", cancel);
      resolve();
    }, delay);
    function cancel() {
      window.clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener("abort", cancel, { once: true });
  });
}

export function AuthForm({ mode, identifier, next, onRegister, onLogin }: {
  mode: "login" | "register";
  identifier: string;
  next: string;
  onRegister: (username: string, loginProblem: string) => void;
  onLogin: (user: User) => void;
}) {
  const [values, setValues] = useState(initialValues);
  const [touched, setTouched] = useState<Partial<Record<Field, boolean>>>({});
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [signupStatus, setSignupStatus] = useState("");
  const request = useRef<AbortController>(null);
  const form = useRef<HTMLFormElement>(null);
  const feedback = useRef<HTMLParagraphElement>(null);
  const signingUp = mode === "register";

  useEffect(() => {
    form.current?.querySelector("input")?.focus();
    return () => request.current?.abort();
  }, []);

  useEffect(() => {
    if (problem) feedback.current?.focus();
  }, [problem]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current) return;
    const data = new FormData(event.currentTarget);
    const password = String(data.get("password"));
    if (signingUp) {
      const fields = Object.keys(values) as Field[];
      const invalid = fields.find((name) => !validRegistration[name](values[name]));
      if (invalid) {
        setTouched({ username: true, email: true, password: true });
        form.current?.querySelector<HTMLInputElement>(`[name="${invalid}"]`)?.focus();
        return;
      }
    } else if (!String(data.get("identifier")).trim() || !password || [...password].length > 128) {
      setProblem("Введите имя пользователя или email и пароль длиной до 128 символов.");
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    setBusy(true);
    setProblem("");
    try {
      if (signingUp) {
        const guest = preferencesStore.getSnapshot().preferences;
        const user = await register({
          username: values.username.trim(), email: values.email.trim(), password,
          preferences: accountPreferences(guest),
        }, signal);
        preferencesStore.seedNewAccount(user.id, guest);
        signal.throwIfAborted();
        setValues((current) => ({ ...current, password: "" }));
        let authenticated: User;
        try {
          const credentials = { identifier: user.username, password };
          setSignupStatus("Аккаунт создан. Выполняем вход…");
          // Register and login share an Nginx service limit of 10 requests/second without a burst.
          await waitForLogin(150, signal);
          try {
            authenticated = await login(credentials, signal);
          } catch (error) {
            const retry = error instanceof ApiError && error.status === 429 && /^\d+$/.test(error.retryAfter ?? "")
              ? Number(error.retryAfter) : 0;
            if (retry < 1 || retry > 30) throw error;
            setSignupStatus(`Аккаунт создан. Повторим вход через ${retry} с.`);
            await waitForLogin(retry * 1000, signal);
            authenticated = await login(credentials, signal);
          }
        } catch (error) {
          if (!signal.aborted) {
            onRegister(user.username, hasStatus(error, 401) ? "Автоматический вход не удался." : errorMessage(error));
          }
          return;
        }
        // Login clears the guest token. Each later mutation also fetches its own token.
        await csrfToken(signal).catch(() => {});
        if (!signal.aborted) onLogin(authenticated);
      } else {
        const authenticated = await login({ identifier: String(data.get("identifier")).trim(), password }, signal);
        if (!signal.aborted) onLogin(authenticated);
      }
    } catch (error) {
      if (signal.aborted) return;
      if (!signingUp && hasStatus(error, 401)) setProblem("Неверное имя пользователя, email или пароль.");
      else if (signingUp && hasStatus(error, 409)) setProblem("Аккаунт с таким именем или email уже существует.");
      else setProblem(errorMessage(error));
    } finally {
      request.current = null;
      if (!signal.aborted) {
        setBusy(false);
        setSignupStatus("");
      }
    }
  }

  function registrationField(name: Field, label: string, type: string, autocomplete: string) {
    const value = values[name];
    const reviewed = touched[name] || value.length > 0;
    const invalid = reviewed && !validRegistration[name](value);
    return <label className="field">
      {label}
      <input name={name} type={type} autoComplete={autocomplete} autoCapitalize="none" required
        aria-describedby={`hint-${name}`} aria-invalid={invalid || undefined}
        onBlur={() => setTouched((current) => ({ ...current, [name]: true }))}
        value={value} onChange={(event) => setValues({ ...values, [name]: event.currentTarget.value })} />
      <small id={`hint-${name}`} className={invalid ? "inline-error" : reviewed ? "inline-success" : undefined}>
        {hints[name]} {invalid ? fieldErrors[name] : reviewed ? "Подходит." : ""}
      </small>
    </label>;
  }

  return (
    <section className="account-panel" aria-labelledby="auth-title">
      <h1 id="auth-title">{signingUp ? "Регистрация" : "Вход"}</h1>
      {!signingUp && identifier && <p className="feedback success" role="status">Аккаунт создан. Войдите, чтобы продолжить.</p>}
      <form ref={form} onSubmit={submit} noValidate>
        <fieldset disabled={busy}>
          {signingUp ? <>
            {registrationField("username", "Имя пользователя", "text", "username")}
            {registrationField("email", "Email", "email", "email")}
            {registrationField("password", "Пароль", "password", "new-password")}
          </> : <>
            <label className="field">Имя пользователя или email
              <input name="identifier" defaultValue={identifier} autoComplete="username"
                autoCapitalize="none" required maxLength={320} />
            </label>
            <label className="field">Пароль
              <input type="password" name="password" autoComplete="current-password" required />
            </label>
          </>}
        </fieldset>
        {signupStatus && <p className="feedback" role="status">{signupStatus}</p>}
        {problem && <p ref={feedback} tabIndex={-1} className="feedback error" role="alert">{problem}</p>}
        <button className="button button-primary" type="submit" disabled={busy}>
          {busy ? "Отправляем…" : signingUp ? "Создать аккаунт" : "Войти"}
        </button>
      </form>
      <Link className="button button-plain" href={authUrl(signingUp ? "login" : "register", next)}>
        {signingUp ? "У меня уже есть аккаунт" : "Создать аккаунт"}
      </Link>
    </section>
  );
}
