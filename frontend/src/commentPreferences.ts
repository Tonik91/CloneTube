export type CommentMode = "flat" | "tree";

const STORAGE_KEY = "clonetube:comment-mode";

export function readCommentMode(): CommentMode {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === "tree" ? "tree" : "flat";
  } catch {
    return "flat";
  }
}

export function saveCommentMode(mode: CommentMode) {
  try {
    window.localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // The preference remains usable for the current page with storage disabled.
  }
}
