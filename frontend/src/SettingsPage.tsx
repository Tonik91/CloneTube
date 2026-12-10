import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { errorMessage, getAccountPreferences, hasStatus, saveAccountPreferences } from "./api";
import type { User } from "./api";
import { authUrl, channelUrl, Link } from "./navigation";
import { PlaylistDialog } from "./PlaylistForm";
import { accountPreferences, DEFAULT_PREFERENCES, PLAYBACK_RATES } from "./preferenceModel";
import { AppearanceChoices, DiscussionPreview } from "./SettingsPreviews";
import { Toast } from "./Toast";
import { preferencesStore, usePreferences } from "./preferences";
import "./settings.css";

const ACCOUNT_ACTION_TIMEOUT_MS = 10000;
type AccountAction = "save" | "restore" | "reset-account";
type Confirmation = Exclude<AccountAction, "save"> | "reset-device";

const confirmations = {
  restore: {
    title: "Восстановить из аккаунта?",
    description: "Сохранённые в аккаунте предпочтения будут применены в этом браузере. Громкость, качество и плотность карточек сохранятся.",
    confirm: "Восстановить",
  },
  "reset-device": {
    title: "Сбросить настройки устройства?",
    description: "В этом браузере будут восстановлены стандартные настройки. Сохранённые предпочтения аккаунта и ваши данные сохранятся.",
    confirm: "Сбросить",
  },
  "reset-account": {
    title: "Сбросить настройки аккаунта?",
    description: "Сохранённые в аккаунте предпочтения станут стандартными. Настройки в ваших браузерах и данные аккаунта сохранятся.",
    confirm: "Сбросить",
  },
} satisfies Record<Confirmation, { title: string; description: string; confirm: string }>;

const pendingLabels: Record<AccountAction, string> = {
  save: "Сохраняем предпочтения…",
  restore: "Восстанавливаем предпочтения…",
  "reset-account": "Сбрасываем настройки аккаунта…",
};

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return <section className="settings-section" aria-labelledby={id}>
    <h2 id={id}>{title}</h2>
    <div className="settings-controls">{children}</div>
  </section>;
}

function Toggle({ name, label, checked, onChange }: {
  name: string;
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return <label className="settings-row settings-toggle">
    <span>{label}</span>
    <input type="checkbox" name={name} checked={checked} onChange={(event) => onChange(event.currentTarget.checked)} />
  </label>;
}

export function SettingsPage({ user, sessionBusy, onSessionChanged }: {
  user: User | null;
  sessionBusy: boolean;
  onSessionChanged: () => void;
}) {
  const { preferences, ready, initializationFailed, storageAvailable, generation, update } = usePreferences();
  const [action, setAction] = useState<AccountAction>();
  const [confirmation, setConfirmation] = useState<Confirmation>();
  const [notice, setNotice] = useState<{ kind: AccountAction; message: string; error?: boolean }>();
  const [toast, setToast] = useState("");
  const request = useRef<AbortController>(null);
  const dismissToast = useCallback(() => setToast(""), []);
  useEffect(() => () => request.current?.abort(), []);

  const accountBusy = !ready || !!action || sessionBusy;
  const dialog = confirmation && confirmations[confirmation];
  const dialogDescription = useId();

  async function accountAction(kind: AccountAction) {
    if (!user || request.current || accountBusy) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(ACCOUNT_ACTION_TIMEOUT_MS)]);
    const previous = accountPreferences(preferencesStore.getSnapshot().preferences);
    const isCurrent = () => !controller.signal.aborted && preferencesStore.getSnapshot().generation === generation;
    request.current = controller;
    setAction(kind);
    setNotice(undefined);
    dismissToast();
    try {
      if (kind === "restore") {
        const saved = await getAccountPreferences(user.id, signal);
        signal.throwIfAborted();
        if (!isCurrent()) return;
        if (!saved) setNotice({ kind, message: "В аккаунте пока нет сохранённых предпочтений." });
        else if (preferencesStore.restore(generation, previous, saved)) {
          setToast("Настройки восстановлены из аккаунта.");
        } else {
          setNotice({ kind, message: "Настройки изменились во время восстановления. Повторите действие.", error: true });
        }
      } else {
        const resetting = kind === "reset-account";
        const values = resetting ? accountPreferences(DEFAULT_PREFERENCES) : previous;
        await saveAccountPreferences(user.id, values, signal);
        signal.throwIfAborted();
        if (isCurrent()) setToast(resetting ? "Настройки аккаунта сброшены." : "Настройки сохранены в аккаунте.");
      }
    } catch (error) {
      if (!isCurrent()) return;
      const sessionChanged = hasStatus(error, 401) || hasStatus(error, 409);
      if (sessionChanged) onSessionChanged();
      setNotice({
        kind,
        message: sessionChanged ? "Сессия изменилась. Войдите в нужный аккаунт и повторите действие." : errorMessage(error),
        error: true,
      });
    } finally {
      if (isCurrent()) setAction(undefined);
      if (request.current === controller) request.current = null;
    }
  }

  function confirm() {
    setConfirmation(undefined);
    if (!confirmation || accountBusy) return;
    if (confirmation === "reset-device") {
      preferencesStore.reset(generation);
      setNotice(undefined);
      setToast("Настройки устройства сброшены.");
    } else {
      void accountAction(confirmation);
    }
  }

  function openConfirmation(kind: Confirmation) {
    if (accountBusy) return;
    dismissToast();
    setNotice(undefined);
    setConfirmation(kind);
  }

  function feedback(inPrivacy: boolean) {
    return <>
      {action && (action === "reset-account") === inPrivacy && <p className="feedback" role="status">{pendingLabels[action]}</p>}
      {notice && (notice.kind === "reset-account") === inPrivacy &&
        <p className={notice.error ? "feedback error" : "feedback"} role={notice.error ? "alert" : "status"}>{notice.message}</p>}
    </>;
  }

  return <div className="settings-page">
    <div className="page-heading"><h1>Настройки</h1></div>
    {!ready && <p className="feedback" role="status">Загружаем предпочтения аккаунта…</p>}
    <fieldset className="settings-fields" disabled={!ready}>
      <Section id="settings-appearance" title="Внешний вид">
        <AppearanceChoices theme={preferences.theme} density={preferences.density}
          onTheme={(theme) => update({ theme })} onDensity={(density) => update({ density })} />
      </Section>

      <Section id="settings-playback" title="Воспроизведение">
        <Toggle name="autoplay" label="Автозапуск видео при открытии" checked={preferences.autoplay}
          onChange={(autoplay) => update({ autoplay })} />
        <Toggle name="autoplay_next" label="Автоматический переход к следующему видео" checked={preferences.autoplay_next}
          onChange={(autoplay_next) => update({ autoplay_next })} />
        <label className="settings-row">
          <span>Предпочитаемое качество</span>
          <select name="quality" value={preferences.quality} onChange={(event) => update({ quality: event.currentTarget.value as typeof preferences.quality })}>
            <option value="auto">Автоматическое</option>
            <option value="best">Наилучшее доступное</option>
            <option value="data-saver">Экономия трафика</option>
          </select>
        </label>
        <label className="settings-row">
          <span>Скорость по умолчанию</span>
          <select name="playback_rate" value={preferences.playback_rate} onChange={(event) => update({ playback_rate: Number(event.currentTarget.value) as typeof preferences.playback_rate })}>
            {PLAYBACK_RATES.map((rate) => <option value={rate} key={rate}>{rate.toLocaleString("ru-RU")}×</option>)}
          </select>
        </label>
        <div className="settings-row settings-volume-row">
          <span>Громкость</span>
          <div className="settings-volume-controls">
            {!preferences.remember_volume && <div className="settings-volume-level">
              <input type="range" name="volume" min="0" max="100" step="1" value={Math.round(preferences.volume * 100)}
                aria-label="Громкость по умолчанию" aria-valuetext={`${Math.round(preferences.volume * 100)}%`}
                onChange={(event) => update({ volume: event.currentTarget.valueAsNumber / 100 })} />
              <span aria-hidden="true">{Math.round(preferences.volume * 100)}%</span>
            </div>}
            <label className="settings-toggle settings-volume-remember">
              <span>Запоминать</span>
              <input type="checkbox" name="remember_volume" checked={preferences.remember_volume}
                onChange={(event) => update({ remember_volume: event.currentTarget.checked })} />
            </label>
          </div>
        </div>
      </Section>

      <Section id="settings-comments" title="Комментарии">
        <Toggle name="comment_mode" label="Древовидные обсуждения" checked={preferences.comment_mode === "tree"}
          onChange={(tree) => update({ comment_mode: tree ? "tree" : "flat" })} />
        <DiscussionPreview mode={preferences.comment_mode} />
      </Section>
    </fieldset>

    <Section id="settings-account" title="Аккаунт">
      {user ? <>
        <p>Вы вошли как <strong>@{user.username}</strong></p>
        <div className="settings-actions">
          <Link className="button settings-secondary" href={channelUrl(user.username, false, true)}>Редактировать профиль канала</Link>
          <Link className="button settings-secondary" href={channelUrl(user.username)}>Мой канал</Link>
        </div>
      </> : <>
        <p>Войдите, чтобы сохранять предпочтения в аккаунте и восстанавливать их на другом устройстве.</p>
        <div className="settings-actions">
          <Link className="button button-primary" href={authUrl("login", "/settings")}>Войти</Link>
          <Link className="button settings-secondary" href={authUrl("register", "/settings")}>Зарегистрироваться</Link>
        </div>
      </>}
    </Section>

    <Section id="settings-privacy" title="Конфиденциальность">
      <p>CloneTube использует данные о взаимодействии с видео для работы счётчиков просмотров и сохраняет ваши предпочтения для удобства использования сервиса</p>
      {user && <div className="settings-actions">
        <Link className="button settings-secondary" href="/studio">Приватные видео и доступ</Link>
        <Link className="button settings-secondary" href="/shared-videos">Доступные мне видео</Link>
      </div>}
      <div className="settings-actions">
        <button className="button settings-secondary" type="button" aria-haspopup="dialog" aria-disabled={accountBusy}
          onClick={() => openConfirmation("reset-device")}>Сбросить настройки устройства</button>
        {user && <button className="button settings-secondary" type="button" aria-haspopup="dialog" aria-disabled={accountBusy}
          onClick={() => openConfirmation("reset-account")}>Сбросить настройки аккаунта</button>}
      </div>
      {feedback(true)}
    </Section>

    <footer className="settings-section settings-footer">
      <div className="settings-controls settings-footer-content">
        <p>CloneTube запомнит ваши настройки на этом устройстве</p>
        {!storageAvailable && <p className="feedback error" role="status">Хранилище браузера недоступно. Изменения действуют до перезагрузки страницы.</p>}
        {user && <>
          <p>Хотите использовать свои предпочтения на других устройствах? Сохраните их в аккаунте</p>
          {initializationFailed && <p className="feedback error" role="status">
            Не удалось загрузить предпочтения аккаунта. Сейчас действуют стандартные настройки. Позже можно повторить восстановление.
          </p>}
          <div className="settings-actions settings-account-actions">
            <button type="button" className="button button-primary" aria-disabled={accountBusy} onClick={() => void accountAction("save")}>
              Сохранить в аккаунте
            </button>
            <button type="button" className="button settings-secondary" aria-haspopup="dialog" aria-disabled={accountBusy}
              onClick={() => openConfirmation("restore")}>Восстановить из аккаунта</button>
          </div>
        </>}
        {feedback(false)}
      </div>
    </footer>
    {dialog && <PlaylistDialog title={dialog.title} descriptionId={dialogDescription} busy={false} onClose={() => setConfirmation(undefined)}>
      <div className="settings-confirmation">
        <p id={dialogDescription}>{dialog.description}</p>
        <div className="studio-dialog-actions">
          <button type="button" className="button settings-secondary" data-dialog-focus onClick={() => setConfirmation(undefined)}>Отмена</button>
          <button type="button" className="button button-primary" onClick={confirm}>{dialog.confirm}</button>
        </div>
      </div>
    </PlaylistDialog>}
    <Toast className="settings-toast" message={toast} onDismiss={dismissToast} />
  </div>;
}
