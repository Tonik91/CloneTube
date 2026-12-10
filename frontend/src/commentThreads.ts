import type { Comment, CommentChange } from "./api";

export const MAX_COMMENT_DEPTH = 50;
const MAX_INDENT = 3;

export function commentTree<T extends Pick<Comment, "id" | "parent_id">>(
  rootId: string, items: readonly T[], collapsed: ReadonlySet<string>,
) {
  const children = new Map<string, T[]>();
  for (const item of items) {
    if (!item.parent_id) continue;
    const siblings = children.get(item.parent_id) ?? [];
    siblings.push(item);
    children.set(item.parent_id, siblings);
  }

  type Row = {
    item: T;
    indent: number;
    hidden: boolean;
    through: number[];
    continues: boolean;
    startsChild: boolean;
  };
  const rows: Row[] = [];
  function visit(parent: string, depth: number, hidden: boolean, through: number[], cappedContinues: boolean) {
    if (depth > MAX_COMMENT_DEPTH) return;
    const siblings = children.get(parent) ?? [];
    const indent = Math.min(depth, MAX_INDENT);
    siblings.forEach((item, index) => {
      const hasNextSibling = index < siblings.length - 1;
      const isCollapsed = collapsed.has(item.id);
      const hasVisibleChild = !isCollapsed && children.has(item.id);
      const capped = indent === MAX_INDENT;
      rows.push({
        item, indent, hidden, through,
        continues: hasNextSibling || (capped && (hasVisibleChild || cappedContinues)),
        startsChild: !capped && hasVisibleChild,
      });
      // Keep a shallower ancestor's rail across this subtree when it has a sibling below.
      const childThrough = !capped && hasNextSibling ? [...through, indent] : through;
      visit(item.id, depth + 1, hidden || isCollapsed, childThrough, capped && (hasNextSibling || cappedContinues));
    });
  }
  visit(rootId, 1, false, [], false);
  return rows;
}

export function commentAncestors(item: Comment, byId: ReadonlyMap<string, Comment>) {
  const ids = new Set<string>();
  let parent = item.parent_id;
  while (parent && ids.size < MAX_COMMENT_DEPTH) {
    ids.add(parent);
    parent = byId.get(parent)?.parent_id ?? null;
  }
  return ids;
}

/** Pages are in server order. Replies added locally stay at the tail until paged in. */
export function appendReplyPage(items: Comment[], localIds: ReadonlySet<string>, incoming: Comment[]) {
  const known = new Map(items.map((item) => [item.id, item]));
  const received = new Set(incoming.map((item) => item.id));
  const paged = items.filter((item) => !localIds.has(item.id));
  const newRows = incoming.filter((item) => !known.has(item.id) || localIds.has(item.id));
  const pending = items.filter((item) => localIds.has(item.id) && !received.has(item.id));
  return [...paged, ...newRows.map((item) => known.get(item.id) ?? item), ...pending];
}

export function applyCommentChange(item: Comment, change: CommentChange): Comment {
  if (!change.deleted) return { ...item, reply_count: change.reply_count };
  return { ...item, ...change, author: null, content: null, reply_to_author: null };
}
