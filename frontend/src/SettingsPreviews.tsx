import { useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { CommentGuides } from "./CommentGuides";
import { Icon } from "./Icon";
import { Avatar } from "./MediaDetails";
import { commentTree } from "./commentThreads";
import type { CommentMode, Preferences } from "./preferenceModel";

const themeOptions = [
  ["light", "Светлая"], ["dark", "Тёмная"], ["system", "Как в системе"],
] as const;
const densityOptions = [["standard", "Стандартная"], ["compact", "Компактная"]] as const;

function MiniScreen({ tone, compact, split }: { tone?: "light" | "dark"; compact?: boolean; split?: boolean }) {
  return <span className="settings-mini-screen" data-tone={tone} data-compact={compact || undefined}
    data-split={split || undefined}>
    <span className="settings-mini-header">
      <Icon name="menu" />
      <span className="settings-mini-search" />
    </span>
    <span className="settings-mini-content">
      <span className="settings-mini-nav">{Array.from({ length: 3 }, (_, index) => <span key={index} />)}</span>
      <span className="settings-mini-feed">
        {Array.from({ length: compact ? 8 : 4 }, (_, index) => <span className="settings-mini-card" key={index} />)}
      </span>
    </span>
  </span>;
}

function PreviewChoice<T extends string>({ name, label, options, value, onChange, preview }: {
  name: string;
  label: string;
  options: readonly (readonly [T, string])[];
  value: T;
  onChange: (choice: T) => void;
  preview: (choice: T) => ReactNode;
}) {
  return <fieldset className="settings-choice-group">
    <legend>{label}</legend>
    <div className="settings-choice-grid">
      {options.map(([choice, text]) => <label className="settings-choice" key={choice}>
        <input type="radio" className="visually-hidden" name={name} value={choice}
          checked={value === choice} onChange={() => onChange(choice)} />
        <span className="settings-choice-preview" aria-hidden="true">{preview(choice)}</span>
        <span className="settings-choice-label">{text}<Icon name="check" /></span>
      </label>)}
    </div>
  </fieldset>;
}

export function AppearanceChoices({ theme, density, onTheme, onDensity }: Pick<Preferences, "theme" | "density"> & {
  onTheme: (theme: Preferences["theme"]) => void;
  onDensity: (density: Preferences["density"]) => void;
}) {
  return <>
    <PreviewChoice name="theme" label="Тема" options={themeOptions} value={theme} onChange={onTheme}
      preview={(choice) => choice === "system" ? <><MiniScreen tone="light" /><MiniScreen tone="dark" split /></>
        : <MiniScreen tone={choice} />} />
    <PreviewChoice name="density" label="Плотность карточек" options={densityOptions} value={density} onChange={onDensity}
      preview={(choice) => <MiniScreen compact={choice === "compact"} />} />
  </>;
}

const root = { id: "root", author: "Ирина", content: "Как удалось снять рассвет?" };
const replies = [
  { id: "first", parent_id: "root", author: "Максим", content: "Поставил камеру на штатив ещё до рассвета." },
  { id: "second", parent_id: "first", author: "Лена", content: "Штатив точно пригодился с таким ветром." },
  { id: "third", parent_id: "second", author: "Максим", content: "Да, снимал из-за скалы." },
  { id: "last", parent_id: "root", author: "Ирина", content: "Спасибо, теперь понятно!" },
];

function PreviewComment({ item, children }: { item: { author: string; content: string }; children?: ReactNode }) {
  return <div className="comment-row">
    <Avatar name={item.author} />
    <div className="comment-body">
      <div className="comment-byline"><strong>{item.author}</strong></div>
      <p className="comment-text">{item.content}</p>
      {children}
    </div>
  </div>;
}

export function DiscussionPreview({ mode }: { mode: CommentMode }) {
  const [collapsed, setCollapsed] = useState(false);
  const tree = mode === "tree";
  const rows = tree ? commentTree(root.id, replies, new Set(collapsed ? ["first"] : []))
    : replies.map((item) => ({ item, indent: 0, hidden: false, through: [], continues: false, startsChild: false }));
  return <figure className="settings-discussion" data-mode={mode}>
    <figcaption>Предпросмотр обсуждения</figcaption>
    <div className={tree ? "comment-tree-thread" : undefined} data-guides={tree ? "" : undefined}>
      <PreviewComment item={root} />
      <div className="thread-actions">
        <div className="thread-replies">
          <ul className={tree ? "comment-tree" : undefined}>
            {rows.map(({ item, indent, hidden, through, continues, startsChild }) =>
              <li key={item.id} hidden={hidden} style={{ "--comment-indent": indent } as CSSProperties}>
                {tree && <CommentGuides through={through} continues={continues} startsChild={startsChild} />}
                <PreviewComment item={item}>
                  {tree && item.id === "first" && <div className="tree-comment-actions">
                    <button className="button button-plain branch-toggle" type="button" aria-expanded={!collapsed}
                      onClick={() => setCollapsed(!collapsed)}>{collapsed ? "Раскрыть ветку" : "Свернуть ветку"}</button>
                  </div>}
                </PreviewComment>
              </li>)}
          </ul>
        </div>
      </div>
    </div>
  </figure>;
}
