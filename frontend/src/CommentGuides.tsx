import type { CSSProperties } from "react";

export function CommentGuides({ through, continues, startsChild, relation }: {
  through: readonly number[];
  continues: boolean;
  startsChild: boolean;
  relation?: "parent" | "reply";
}) {
  return <span className="comment-guides" aria-hidden="true">
    {through.map((lane) => <span key={lane} className="comment-rail comment-rail-through"
      style={{ "--guide-lane": lane } as CSSProperties} />)}
    <span className="comment-rail comment-rail-incoming" data-continues={continues}
      data-highlight={relation === "reply" ? "" : undefined} />
    {startsChild && <span className="comment-rail comment-rail-outgoing"
      data-highlight={relation === "parent" ? "" : undefined} />}
  </span>;
}
