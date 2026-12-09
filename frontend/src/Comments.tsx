import { useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties, FocusEvent, FormEvent, ReactNode } from "react";
import { addComment, deleteComment, errorMessage, hasStatus, listComments, updateComment } from "./api";
import type { Comment, CommentChange, CommentPage, User } from "./api";
import { Icon } from "./Icon";
import { readCommentMode, saveCommentMode } from "./commentPreferences";
import type { CommentMode } from "./commentPreferences";
import { appendReplyPage, applyCommentChange, commentAncestors, commentTree, MAX_COMMENT_DEPTH } from "./commentThreads";
import { Avatar, countLabel } from "./MediaDetails";
import { Link, authUrl, channelUrl, watchUrl } from "./navigation";

const commentDateFormat = new Intl.DateTimeFormat(globalThis.navigator?.languages, { dateStyle: "medium", timeStyle: "short" });

function useCommentPages(videoId: string, onAccessChange: () => void, rootId?: string, enabled = true) {
  const [page, setPage] = useState<CommentPage & { localIds: Set<string> }>({
    items: [], next_cursor: null, localIds: new Set(),
  });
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
      const result = await listComments(videoId, rootId, cursor, controller.signal);
      if (controller.signal.aborted) return;
      setPage((current) => {
        const incoming = result.items.filter(({ id }) => !removed.current.has(id));
        if (rootId) {
          const localIds = new Set(current.localIds);
          for (const { id } of incoming) localIds.delete(id);
          return { items: appendReplyPage(current.items, current.localIds, incoming),
            next_cursor: result.next_cursor, localIds };
        }
        const known = new Set(current.items.map(({ id }) => id));
        return { ...current, items: [...current.items, ...incoming.filter(({ id }) => !known.has(id))],
          next_cursor: result.next_cursor };
      });
    } catch (error) {
      if (!controller.signal.aborted) {
        setProblem(hasStatus(error, 404) ? "Обсуждение недоступно." : errorMessage(error));
        if (hasStatus(error, 404)) {
          setPage({ items: [], next_cursor: null, localIds: new Set() });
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
    setPage((current) => {
      if (current.items.some(({ id }) => id === comment.id)) return current;
      if (!rootId) return { ...current, items: [comment, ...current.items] };
      return { ...current, items: [...current.items, comment], localIds: new Set(current.localIds).add(comment.id) };
    });
  }

  function update(id: string, change: (item: Comment) => Comment) {
    setPage((current) => ({
      ...current,
      items: current.items.map((item) => item.id === id ? change(item) : item),
    }));
  }

  function reconcileChanges(changes: CommentChange[]) {
    const byId = new Map<string, CommentChange>();
    for (const change of changes) {
      if (change.deleted && change.reply_count === 0) removed.current.add(change.id);
      else byId.set(change.id, change);
    }
    setPage((current) => ({ ...current, items: current.items.flatMap((item) => {
      if (removed.current.has(item.id)) return [];
      const change = byId.get(item.id);
      return [change ? applyCommentChange(item, change) : item];
    }) }));
  }

  function updateAncestors(ids: ReadonlySet<string>, offset: number) {
    setPage((current) => ({
      ...current,
      items: current.items.map((item) => ids.has(item.id)
        ? { ...item, reply_count: Math.max(0, item.reply_count + offset) }
        : item),
    }));
  }

  return { ...page, loading, problem, load, insert, update, reconcileChanges, updateAncestors };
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

function CommentForm({ reply, initialContent, onCancel, onSubmit, disabled }: {
  reply?: boolean;
  disabled?: boolean;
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
    if (disabled || busy.current || !valid) return;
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
      <button type="submit" className="button button-primary" disabled={disabled || pending || !valid}>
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

function CommentRow({ item, addressee, user, replyVisible, onReplyFocus, onReply, onEdit, onEditError, onDelete, mutating, tree, branchControl, relationship }: {
  item: Comment;
  addressee?: string | null;
  user: User | null;
  replyVisible: boolean;
  onReplyFocus: ReplyFocus;
  onReply: () => void;
  onEdit: (text: string, signal: AbortSignal) => Promise<void>;
  onEditError: (error: unknown) => string;
  onDelete: () => void;
  mutating: boolean;
  tree?: boolean;
  branchControl?: ReactNode;
  relationship?: "parent" | "reply";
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

  const jumpToParent = tree && item.depth > 3 && item.parent_id;
  const replyButton = item.depth >= MAX_COMMENT_DEPTH
    ? <p className="muted comment-depth-limit">Предел вложенности — {MAX_COMMENT_DEPTH} уровней ответов.</p>
    : user
      ? <button {...replyAction} type="button" onClick={onReply}>Ответить</button>
      : <Link {...replyAction} href={authUrl("login", watchUrl(item.video_id))}>Ответить</Link>;
  const parentLink = addressee ? `@${addressee}` : "К родительскому комментарию";

  return <div className="comment-row" data-comment-id={item.id} id={`comment-${item.id}`} tabIndex={-1}
    data-relationship={relationship}>
    <Avatar name={item.author ?? "—"} />
    <div className="comment-body">
      {item.deleted ? <p className="muted">
        Комментарий удалён
        {jumpToParent && <>{" "}<a className="comment-parent" href={`#comment-${item.parent_id}`}>К родителю</a></>}
      </p> : <>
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
          {jumpToParent
            ? <a className="comment-addressee comment-parent" href={`#comment-${item.parent_id}`}
              aria-label={addressee ? `К родительскому комментарию ${parentLink}` : parentLink}>{parentLink}</a>
            : addressee
              ? <Link className="comment-addressee" href={channelUrl(addressee)}>@{addressee}</Link>
              : <span className="muted">Адресат недоступен</span>}{" "}
        </>}{item.content}</p>}
      </>}
      {tree ? <div className="tree-comment-actions">
        {branchControl}
        {!item.deleted && !editing && replyButton}
      </div> : !item.deleted && !editing && replyButton}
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
          <button className="button button-subtle" type="button" disabled={mutating} onClick={(event) => {
            const menu = event.currentTarget.closest("details");
            if (menu) menu.open = false;
            onDelete();
          }}>Удалить</button>
        </div>
      </details>}
  </div>;
}

function Thread({ root, thread, mode, target, activeReply, onReplyFocus, onTarget, onChangeRoot, onReconcileRoot }: {
  root: Comment;
  thread: ThreadActions;
  mode: CommentMode;
  target?: Comment;
  activeReply?: string;
  onReplyFocus: ReplyFocus;
  onTarget: (target: Comment | undefined, previous?: Comment) => void;
  onChangeRoot: (change: (item: Comment) => Comment) => void;
  onReconcileRoot: (change: CommentChange) => void;
}) {
  const { videoId, user, onMutated, onAccessChange, onSessionExpired } = thread;
  const [expanded, setExpanded] = useState(false);
  const [opened, setOpened] = useState(false);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const [pointed, setPointed] = useState<string>();
  const [focused, setFocused] = useState<string>();
  const [problem, setProblem] = useState("");
  const mutation = useRef(false);
  const [mutating, setMutating] = useState(false);
  const hasReplies = root.reply_count > 0;
  const showReplies = expanded && hasReplies;
  const replies = useCommentPages(videoId, onAccessChange, root.id, showReplies);
  const byId = new Map(replies.items.map((item) => [item.id, item]));
  byId.set(root.id, root);
  const tree = mode === "tree";
  const rows = tree ? commentTree(root.id, replies.items, collapsed)
    : replies.items.map((item) => ({ item, indent: 0, hidden: false, through: [], continues: false, startsChild: false }));
  const relatedReply = focused ?? pointed;
  const relatedParent = relatedReply ? byId.get(relatedReply)?.parent_id : null;

  useEffect(() => {
    const anchor = `comment-${root.id}`;
    if (window.location.hash === `#${anchor}`) {
      document.getElementById(anchor)?.scrollIntoView();
    }
  }, [root.id]);

  function rowId(element: EventTarget | null) {
    return element instanceof Element ? element.closest<HTMLElement>("[data-comment-id]")?.dataset.commentId : undefined;
  }

  function relationship(id: string) {
    if (!tree || !relatedParent) return undefined;
    if (id === relatedParent) return "parent";
    if (id === relatedReply) return "reply";
  }

  function toggleBranch(id: string) {
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function report(error: unknown) {
    if (hasStatus(error, 401)) {
      onSessionExpired();
      return "";
    }
    if (!hasStatus(error, 404)) return errorMessage(error);
    onAccessChange();
    return "Комментарий или обсуждение недоступны.";
  }

  function beginMutation() {
    if (mutation.current) return false;
    mutation.current = true;
    setMutating(true);
    setProblem("");
    return true;
  }

  function endMutation() {
    mutation.current = false;
    setMutating(false);
  }

  function changeReplyCount(offset: number) {
    onChangeRoot((item) => ({ ...item, reply_count: Math.max(0, item.reply_count + offset) }));
  }

  async function reply(text: string) {
    if (!target || target.depth >= MAX_COMMENT_DEPTH || !beginMutation()) return false;
    try {
      const item = await addComment(videoId, text, { root: root.id, target: target.id });
      replies.insert(item);
      const ancestors = commentAncestors(item, byId);
      replies.updateAncestors(ancestors, 1);
      setCollapsed((current) => new Set([...current].filter((id) => !ancestors.has(id))));
      changeReplyCount(1);
      onTarget(undefined, target);
      setOpened(true);
      setExpanded(true);
      onMutated();
      return true;
    } catch (error) {
      setProblem(report(error));
      return false;
    } finally {
      endMutation();
    }
  }

  async function remove(item: Comment) {
    if (!beginMutation()) return;
    try {
      const { items } = await deleteComment(videoId, item.id);
      if (target?.id === item.id) onTarget(undefined, target);
      replies.reconcileChanges(items.filter(({ id }) => id !== root.id));
      const rootChange = items.find(({ id }) => id === root.id);
      if (rootChange) onReconcileRoot(rootChange);
      onMutated();
    } catch (error) {
      setProblem(report(error));
    } finally {
      endMutation();
    }
  }

  async function edit(item: Comment, text: string, signal: AbortSignal) {
    const updated = await updateComment(videoId, item.id, text, signal);
    if (signal.aborted) return;
    if (item.id === root.id) {
      onChangeRoot((current) => ({ ...current, content: updated.content, updated_at: updated.updated_at }));
    } else {
      replies.update(item.id, (current) => current.deleted ? current
        : { ...current, content: updated.content, updated_at: updated.updated_at });
    }
  }

  function renderReplyForm(item: Comment) {
    return user && !item.deleted && target?.id === item.id && <div className="reply-form">
      {item.author && !item.deleted && <p className="muted">Ответ для @{item.author}</p>}
      <CommentForm key={target.id} reply disabled={mutating} onSubmit={reply} onCancel={() => onTarget(undefined, target)} />
    </div>;
  }

  return <li className={tree ? "comment-thread comment-tree-thread" : "comment-thread"}
    data-guides={tree && showReplies && replies.items.length > 0 ? "" : undefined}
    onPointerOver={tree ? (event) => {
      if (event.pointerType !== "touch") setPointed(rowId(event.target));
    } : undefined}
    onPointerOut={tree ? (event) => {
      if (event.pointerType !== "touch") setPointed(rowId(event.relatedTarget));
    } : undefined}
    onFocus={tree ? (event) => setFocused(rowId(event.target)) : undefined}
    onBlur={tree ? (event) => setFocused(rowId(event.relatedTarget)) : undefined}>
    <CommentRow item={root} user={user} tree={tree} mutating={mutating} replyVisible={activeReply === root.id} onReplyFocus={onReplyFocus}
      onReply={() => onTarget(root)} relationship={relationship(root.id)}
      onEdit={(text, signal) => edit(root, text, signal)} onEditError={report} onDelete={() => void remove(root)} />
    <div className="thread-actions">
      {renderReplyForm(root)}
      {hasReplies && <div className="root-replies-control">
        <button className="button button-plain replies-toggle" type="button" aria-expanded={showReplies}
          onClick={() => {
            setOpened(true);
            setExpanded(!showReplies);
          }}>
          {showReplies ? "Скрыть ответы" : "Показать ответы"} ({countLabel(root.reply_count, ["ответ", "ответа", "ответов"])})
        </button>
      </div>}
      {hasReplies && opened && <div className="thread-replies" hidden={!showReplies}>
        <ul className={tree ? "comment-tree" : undefined}>
          {rows.map(({ item, indent, hidden, through, continues, startsChild }) => {
            const relation = relationship(item.id);
            return <li key={item.id} hidden={hidden} data-depth={item.depth} data-parent-id={item.parent_id}
              style={{ "--comment-indent": indent } as CSSProperties}>
              {tree && <span className="comment-guides" aria-hidden="true">
                {through.map((lane) => <span key={lane} className="comment-rail comment-rail-through"
                  style={{ "--guide-lane": lane } as CSSProperties} />)}
                <span className="comment-rail comment-rail-incoming" data-continues={continues}
                  data-highlight={relation === "reply" ? "" : undefined} />
                {startsChild && <span className="comment-rail comment-rail-outgoing"
                  data-highlight={relation === "parent" ? "" : undefined} />}
              </span>}
              <CommentRow item={item} mutating={mutating} tree={tree} relationship={relation}
                addressee={byId.get(item.parent_id ?? "")?.deleted ? null : item.reply_to_author} user={user}
                replyVisible={activeReply === item.id} onReplyFocus={onReplyFocus}
                onReply={() => onTarget(item)}
                onEdit={(text, signal) => edit(item, text, signal)} onEditError={report}
                onDelete={() => void remove(item)}
                branchControl={tree && item.reply_count > 0 && <button className="button button-plain branch-toggle"
                  type="button" aria-expanded={!collapsed.has(item.id)}
                  aria-label={`${collapsed.has(item.id) ? "Раскрыть ветку" : "Свернуть ветку"} (${item.reply_count})`}
                  onClick={() => toggleBranch(item.id)}>
                  {countLabel(item.reply_count, ["ответ", "ответа", "ответов"])}
                </button>} />
              {renderReplyForm(item)}
            </li>;
          })}
        </ul>
        {!replies.loading && !replies.problem && !replies.items.length && <p className="muted feedback">Ответов пока нет.</p>}
        <PageControls page={replies} moreLabel="Показать ещё ответы" />
      </div>}
      {problem && <p className="feedback error" role="alert">{problem}</p>}
    </div>
  </li>;
}

export function Comments({ count, ...thread }: ThreadActions & { count: number }) {
  const { videoId, user, onMutated, onSessionExpired, onAccessChange } = thread;
  const roots = useCommentPages(videoId, onAccessChange);
  const [mode, setMode] = useState(readCommentMode);
  function changeMode(next: CommentMode) {
    setMode(next);
    saveCommentMode(next);
  }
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
    <div className="comments-heading">
      <h2 id="comments-heading">{countLabel(count, ["комментарий", "комментария", "комментариев"])}</h2>
      <div className="comment-modes" role="group" aria-label="Режим отображения комментариев">
        <button type="button" className="button button-plain" aria-pressed={mode === "flat"}
          onClick={() => changeMode("flat")}>Обычный</button>
        <button type="button" className="button button-plain" aria-pressed={mode === "tree"}
          onClick={() => changeMode("tree")}>Дерево</button>
      </div>
    </div>
    {user ? <div className="comment-compose">
      <Avatar name={user.username} />
      <CommentForm onSubmit={submit} />
    </div> : <Link className="button sign-in" href={authUrl("login", watchUrl(videoId))}>
      Войти, чтобы комментировать
    </Link>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    <ul className="comment-list">{roots.items.map((item) =>
      <Thread key={item.id} root={item} thread={thread} mode={mode} activeReply={activeReply} onReplyFocus={focusReply}
        target={(target?.root_id ?? target?.id) === item.id ? target : undefined} onTarget={changeTarget}
        onChangeRoot={(change) => roots.update(item.id, change)}
        onReconcileRoot={(change) => roots.reconcileChanges([change])} />)}</ul>
    {!roots.loading && !roots.problem && !roots.items.length && <p className="muted feedback">Комментариев пока нет.</p>}
    <PageControls page={roots} moreLabel="Показать ещё комментарии" />
  </section>;
}
