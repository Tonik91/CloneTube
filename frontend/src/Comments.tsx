import { useCallback, useEffect, useRef, useState } from "react";
import type { FocusEvent, FormEvent } from "react";
import { addComment, deleteComment, errorMessage, hasStatus, listComments, updateComment } from "./api";
import type { Comment, CommentPage, User } from "./api";
import { Icon } from "./Icon";
import { Avatar, countLabel } from "./MediaDetails";
import { Link, authUrl, channelUrl, watchUrl } from "./navigation";

const commentDateFormat = new Intl.DateTimeFormat(globalThis.navigator?.languages, { dateStyle: "medium", timeStyle: "short" });

// Date.parse keeps milliseconds. The API cursor also distinguishes PostgreSQL microseconds.
function submillisecond(value: string) {
  return Number(/\.\d{3}(\d{1,3})/.exec(value)?.[1].padEnd(3, "0") ?? 0);
}

function oldestFirst(left: Comment, right: Comment) {
  return Date.parse(left.created_at) - Date.parse(right.created_at) ||
    submillisecond(left.created_at) - submillisecond(right.created_at) ||
    left.id.localeCompare(right.id);
}

function useCommentPages(videoId: string, onAccessChange: () => void, rootId?: string, enabled = true) {
  const [page, setPage] = useState<CommentPage>({ items: [], next_cursor: null });
  const [loading, setLoading] = useState(enabled);
  const [problem, setProblem] = useState("");
  const request = useRef<AbortController | null>(null);
  const initialized = useRef(false);
  const removed = useRef(new Set<string>());
  const load = useCallback(async (cursor: string | null) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setProblem("");
    try {
      let next = cursor;
      do {
        const result = await listComments(videoId, rootId, next, controller.signal);
        if (controller.signal.aborted) return;
        setPage((current) => {
          const known = new Set(current.items.map(({ id }) => id));
          return { items: [...current.items, ...result.items.filter(({ id }) => !known.has(id) && !removed.current.has(id))],
            next_cursor: result.next_cursor };
        });
        next = result.next_cursor;
      } while (rootId && next);
    } catch (error) {
      if (!controller.signal.aborted) {
        setProblem(hasStatus(error, 404) ? "Обсуждение недоступно." : errorMessage(error));
        if (hasStatus(error, 404)) {
          setPage({ items: [], next_cursor: null });
          onAccessChange();
        }
      }
    } finally {
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }, [videoId, rootId, onAccessChange]);

  useEffect(() => {
    if (!enabled || initialized.current) return;
    initialized.current = true;
    void load(null);
  }, [enabled, load]);

  useEffect(() => () => {
    request.current?.abort();
    request.current = null;
    initialized.current = false;
  }, []);

  function insert(comment: Comment) {
    setPage((current) => ({
      ...current, items: [comment, ...current.items.filter(({ id }) => id !== comment.id)],
    }));
  }

  function update(id: string, change: (item: Comment) => Comment) {
    setPage((current) => ({
      ...current,
      items: current.items.map((item) => item.id === id ? change(item) : item),
    }));
  }

  function remove(id: string) {
    removed.current.add(id);
    setPage((current) => ({ ...current, items: current.items.filter((item) => item.id !== id) }));
  }

  return { ...page, loading, problem, load, insert, update, remove };
}

type Pages = ReturnType<typeof useCommentPages>;

function PageControls({ page, moreLabel }: { page: Pages; moreLabel?: string }) {
  return <>
    {page.loading && <p className="muted feedback" role="status">Загружаем обсуждение…</p>}
    {page.problem && <p className="feedback error" role="alert">{page.problem}</p>}
    {(page.problem || page.next_cursor && moreLabel) && <button className="button button-subtle" type="button" disabled={page.loading}
      onClick={() => void page.load(page.next_cursor)}>{page.problem ? "Повторить" : moreLabel}</button>}
  </>;
}

function CommentForm({ reply, initialContent, onCancel, onSubmit }: {
  reply?: boolean;
  initialContent?: string;
  onCancel?: () => void;
  onSubmit: (text: string) => Promise<boolean>;
}) {
  const [text, setText] = useState(initialContent ?? "");
  const [pending, setPending] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const busy = useRef(false);
  const editing = initialContent !== undefined;
  const isRootComposer = !reply && !editing;
  const [active, setActive] = useState(!isRootComposer);
  const tooLong = [...text].length > 4000;
  const valid = text.trim() && !text.includes("\0") && !tooLong;
  useEffect(() => {
    if (reply || editing) input.current?.focus();
  }, [reply, editing]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy.current || !valid) return;
    busy.current = true;
    setPending(true);
    try {
      if (await onSubmit(text)) {
        setText("");
        if (isRootComposer) {
          input.current?.blur();
          setActive(false);
        }
      } else if (isRootComposer) {
        input.current?.focus();
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  const label = reply ? "Текст ответа" : "Текст комментария";
  return <form className="comment-form" onSubmit={submit}>
    <textarea ref={input} aria-label={label} placeholder={reply ? "Напишите ответ…" : "Добавьте комментарий…"}
      rows={active ? 2 : 1} value={text} onFocus={() => setActive(true)}
      onChange={(event) => setText(event.currentTarget.value)} readOnly={pending}
      onKeyDown={(event) => {
        if (editing || event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing ||
          event.nativeEvent.keyCode === 229) return;
        event.preventDefault();
        if (!event.repeat && !busy.current && valid) event.currentTarget.form?.requestSubmit();
      }} />
    {tooLong && <p className="inline-error">Допустимо до 4000 символов.</p>}
    {text.includes("\0") && <p className="inline-error">Текст содержит недопустимый символ.</p>}
    {active && <div className="form-actions">
      {onCancel && <button type="button" className="button button-plain" onClick={onCancel} disabled={pending}>Отмена</button>}
      <button type="submit" className="button button-primary" disabled={pending || !valid}>
        {editing ? "Сохранить" : reply ? "Отправить ответ" : "Оставить комментарий"}
      </button>
    </div>}
  </form>;
}

type ThreadActions = {
  videoId: string;
  user: User | null;
  onMutated: () => void;
  onSessionExpired: () => void;
  onAccessChange: () => void;
};

type ReplyFocus = (id: string, focused: boolean) => void;

function CommentRow({ item, addressee, user, replyVisible, onReplyFocus, onReply, onEdit, onEditError, onDelete }: {
  item: Comment;
  addressee?: Comment;
  user: User | null;
  replyVisible: boolean;
  onReplyFocus: ReplyFocus;
  onReply: () => void;
  onEdit: (text: string, signal: AbortSignal) => Promise<void>;
  onEditError: (error: unknown) => string;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [problem, setProblem] = useState("");
  const request = useRef<AbortController | null>(null);
  const menu = useRef<HTMLElement>(null);
  useEffect(() => () => request.current?.abort(), []);

  function finishEditing() {
    setEditing(false);
    setProblem("");
    requestAnimationFrame(() => menu.current?.focus());
  }

  async function save(text: string) {
    const controller = new AbortController();
    request.current = controller;
    setProblem("");
    try {
      await onEdit(text, controller.signal);
      if (!controller.signal.aborted) finishEditing();
      return true;
    } catch (error) {
      if (!controller.signal.aborted) setProblem(onEditError(error));
      return false;
    } finally {
      request.current = null;
    }
  }

  const replyAction = {
    className: "button button-plain comment-reply-action",
    "data-reply-action": replyVisible ? "visible" : "hidden",
    onFocus: (event: FocusEvent<HTMLElement>) => {
      if (event.currentTarget.matches(":focus-visible")) onReplyFocus(item.id, true);
    },
    onBlur: () => onReplyFocus(item.id, false),
  };

  return <div className="comment-row" data-comment-id={item.id}>
    <Avatar name={item.author ?? "—"} />
    <div className="comment-body">
      {item.deleted ? <p className="muted">Комментарий удалён</p> : <>
        <div className="comment-byline">
          {item.author && <Link href={channelUrl(item.author)}>@{item.author}</Link>}
          <time dateTime={item.created_at}>{commentDateFormat.format(new Date(item.created_at))}</time>
          {item.updated_at !== item.created_at && <span className="muted" title="Отредактировано">ред.</span>}
        </div>
        {editing && user?.username === item.author ? <>
          <CommentForm reply={Boolean(item.parent_id)} initialContent={item.content ?? ""}
            onSubmit={save} onCancel={finishEditing} />
          {problem && <p className="feedback error" role="alert">{problem}</p>}
        </> : <p className="comment-text">{item.reply_to_id && <>
          {addressee && !addressee.deleted && addressee.author
            ? <Link className="comment-addressee" href={channelUrl(addressee.author)}>@{addressee.author}</Link>
            : <span className="muted">Адресат недоступен</span>}{" "}
        </>}{item.content}</p>}
        {!editing && (user
          ? <button {...replyAction} type="button" onClick={onReply}>Ответить</button>
          : <Link {...replyAction} href={authUrl("login", watchUrl(item.video_id))}>Ответить</Link>)}
      </>}
    </div>
    {!item.deleted && user && user.username === item.author &&
      <details className="comment-menu" name="comment-actions" hidden={editing}>
        <summary ref={menu} className="icon-button" aria-label="Действия комментария"><Icon name="more" /></summary>
        <div className="comment-menu-panel">
          <button className="button button-subtle" type="button" onClick={(event) => {
            const details = event.currentTarget.closest("details");
            if (details) details.open = false;
            setEditing(true);
          }}>Редактировать</button>
          <button className="button button-subtle" type="button" onClick={(event) => {
            const menu = event.currentTarget.closest("details");
            if (menu) menu.open = false;
            onDelete();
          }}>Удалить</button>
        </div>
      </details>}
  </div>;
}

function Thread({ root, thread, target, activeReply, onReplyFocus, onTarget, onChangeRoot, onDeleteRoot }: {
  root: Comment;
  thread: ThreadActions;
  target?: Comment;
  activeReply?: string;
  onReplyFocus: ReplyFocus;
  onTarget: (target: Comment | undefined, previous?: Comment) => void;
  onChangeRoot: (change: (item: Comment) => Comment) => void;
  onDeleteRoot: () => void;
}) {
  const { videoId, user, onMutated, onAccessChange, onSessionExpired } = thread;
  const [expanded, setExpanded] = useState(false);
  const [problem, setProblem] = useState("");
  const deleting = useRef(new Set<string>());
  const hasReplies = root.reply_count > 0;
  const showReplies = expanded && hasReplies;
  const replies = useCommentPages(videoId, onAccessChange, root.id, showReplies);
  const byId = new Map(replies.items.map((item) => [item.id, item]));
  byId.set(root.id, root);

  function report(error: unknown) {
    if (hasStatus(error, 401)) {
      onSessionExpired();
      return "";
    }
    if (!hasStatus(error, 404)) return errorMessage(error);
    onAccessChange();
    return "Комментарий или обсуждение недоступны.";
  }

  function changeReplyCount(offset: number) {
    onChangeRoot((item) => ({ ...item, reply_count: Math.max(0, item.reply_count + offset) }));
  }

  async function reply(text: string) {
    if (!target || root.deleted) return false;
    setProblem("");
    try {
      const item = await addComment(videoId, text, { root: root.id, target: target.id });
      replies.insert(item);
      changeReplyCount(1);
      onTarget(undefined, target);
      setExpanded(true);
      onMutated();
      return true;
    } catch (error) {
      setProblem(report(error));
      return false;
    }
  }

  async function remove(item: Comment) {
    if (deleting.current.has(item.id)) return;
    deleting.current.add(item.id);
    setProblem("");
    try {
      await deleteComment(videoId, item.id);
      if (target && (target.id === item.id || item.id === root.id)) onTarget(undefined, target);
      if (item.id === root.id) onDeleteRoot();
      else {
        replies.update(item.id, (reply) => ({ ...reply, deleted: true, content: null, author: null }));
        changeReplyCount(-1);
      }
      onMutated();
    } catch (error) {
      setProblem(report(error));
    } finally {
      deleting.current.delete(item.id);
    }
  }

  async function edit(item: Comment, text: string, signal: AbortSignal) {
    const updated = await updateComment(videoId, item.id, text, signal);
    if (signal.aborted) return;
    if (item.id === root.id) {
      onChangeRoot((current) => ({ ...current, content: updated.content, updated_at: updated.updated_at }));
    } else {
      replies.update(item.id, (current) => current.deleted ? current : updated);
    }
  }

  function renderReplyForm(item: Comment) {
    return user && target?.id === item.id && <div className="reply-form">
      {item.author && !item.deleted && <p className="muted">Ответ для @{item.author}</p>}
      <CommentForm key={target.id} reply onSubmit={reply} onCancel={() => onTarget(undefined, target)} />
    </div>;
  }

  return <li className="comment-thread">
    <CommentRow item={root} user={user} replyVisible={activeReply === root.id} onReplyFocus={onReplyFocus}
      onReply={() => onTarget(root)}
      onEdit={(text, signal) => edit(root, text, signal)} onEditError={report} onDelete={() => void remove(root)} />
    <div className="thread-actions">
      {renderReplyForm(root)}
      {hasReplies && <button className="button button-plain replies-toggle" type="button" aria-expanded={showReplies}
        onClick={() => {
          if (showReplies && target?.parent_id) onTarget(undefined, target);
          setExpanded(!showReplies);
        }}>
        {showReplies ? "Скрыть ответы" : "Показать ответы"} ({countLabel(root.reply_count, ["ответ", "ответа", "ответов"])})
      </button>}
      {showReplies && <div className="thread-replies">
        <PageControls page={replies} />
        {/* A newest-first API must be exhausted before the oldest reply is known. */}
        {!replies.loading && !replies.problem && !replies.next_cursor && <ul>
          {[...replies.items].sort(oldestFirst).map((item) => <li key={item.id}>
          <CommentRow item={item} addressee={byId.get(item.reply_to_id ?? "")} user={user}
            replyVisible={activeReply === item.id} onReplyFocus={onReplyFocus}
            onReply={() => onTarget(item)}
            onEdit={(text, signal) => edit(item, text, signal)} onEditError={report} onDelete={() => void remove(item)} />
          {renderReplyForm(item)}
        </li>)}</ul>}
      </div>}
      {problem && <p className="feedback error" role="alert">{problem}</p>}
    </div>
  </li>;
}

export function Comments({ count, ...thread }: ThreadActions & { count: number }) {
  const { videoId, user, onMutated, onSessionExpired, onAccessChange } = thread;
  const roots = useCommentPages(videoId, onAccessChange);
  const [problem, setProblem] = useState("");
  const [target, setTarget] = useState<Comment>();
  const discussion = useRef<HTMLElement>(null);
  const [context, setContext] = useState<{ id?: string; source: "pointer" | "touch" | "keyboard" }>();
  const activeReply = context?.id ?? (context?.source === "touch" ? undefined : target?.id);

  function rowAt(element: EventTarget | null) {
    const row = element instanceof Element ? element.closest<HTMLElement>("[data-comment-id]") : null;
    return row && discussion.current?.contains(row) ? row : null;
  }

  function focusReply(id: string, focused: boolean) {
    setContext((current) => focused ? { id, source: "keyboard" }
      : current?.id === id && current.source === "keyboard" ? undefined : current);
  }

  useEffect(() => {
    function closeOutside(event: PointerEvent) {
      const open = discussion.current?.querySelector<HTMLDetailsElement>(".comment-menu[open]");
      if (open && !open.contains(event.target as Node)) open.open = false;
    }
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const open = discussion.current?.querySelector<HTMLDetailsElement>(".comment-menu[open]");
      if (!open) return;
      open.open = false;
      open.querySelector("summary")?.focus();
    }
    function activateTouch(event: MouseEvent) {
      // Scrolling and long-press selection do not produce a normal tap click.
      if (!(event instanceof PointerEvent) || event.pointerType !== "touch" ||
        !(event.target instanceof Element) || window.getSelection()?.isCollapsed === false) return;
      if (event.target.closest("[data-reply-action]")) return;
      const row = rowAt(event.target);
      const interactive = event.target.closest("a, button, summary, input, textarea, select, [contenteditable]");
      setContext({ id: interactive ? undefined : row?.dataset.commentId, source: "touch" });
    }
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", closeOnEscape);
    document.addEventListener("click", activateTouch);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", closeOnEscape);
      document.removeEventListener("click", activateTouch);
    };
  }, []);

  function changeTarget(next: Comment | undefined, previous?: Comment) {
    setTarget((current) => previous && current !== previous ? current : next && { ...next });
  }


  async function submit(text: string) {
    setProblem("");
    try {
      roots.insert(await addComment(videoId, text));
      onMutated();
      return true;
    } catch (error) {
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        setProblem(errorMessage(error));
        if (hasStatus(error, 404)) onAccessChange();
      }
      return false;
    }
  }

  return <section ref={discussion} className="watch-comments" aria-labelledby="comments-heading"
    onPointerOver={(event) => {
      if (event.pointerType === "touch") return;
      const row = rowAt(event.target);
      if (row && row !== rowAt(event.relatedTarget)) setContext({ id: row.dataset.commentId, source: "pointer" });
    }}
    onPointerOut={(event) => {
      if (event.pointerType === "touch") return;
      const row = rowAt(event.target);
      if (row && row !== rowAt(event.relatedTarget)) {
        setContext((current) => current?.source === "pointer" && current.id === row.dataset.commentId ? undefined : current);
      }
    }}>
    <h2 id="comments-heading">{countLabel(count, ["комментарий", "комментария", "комментариев"])}</h2>
    {user ? <div className="comment-compose">
      <Avatar name={user.username} />
      <CommentForm onSubmit={submit} />
    </div> : <Link className="button sign-in" href={authUrl("login", watchUrl(videoId))}>
      Войти, чтобы комментировать
    </Link>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    <ul className="comment-list">{roots.items.map((item) =>
      <Thread key={item.id} root={item} thread={thread} activeReply={activeReply} onReplyFocus={focusReply}
        target={(target?.parent_id ?? target?.id) === item.id ? target : undefined} onTarget={changeTarget}
        onChangeRoot={(change) => roots.update(item.id, change)}
        onDeleteRoot={() => roots.remove(item.id)} />)}</ul>
    <PageControls page={roots} moreLabel="Показать ещё комментарии" />
  </section>;
}
