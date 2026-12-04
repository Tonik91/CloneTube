import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("social actions present server state and keep the canonical destination for guests", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  const render = (component, props) => renderToStaticMarkup(createElement(component, props));
  try {
    const { ReactionButtons, SubscribeButton } = await vite.ssrLoadModule("/src/SocialActions.tsx");
    const { Comments } = await vite.ssrLoadModule("/src/Comments.tsx");
    const id = "3ea24d88-cd1b-4929-8cdf-b54863cea1a3";
    const returnTo = `/watch/${id}`;
    const initial = { my_reaction: "DISLIKE", like_count: 23 };
    const user = { username: "tester", channel_id: "viewer-channel" };
    const channel = {
      id: "author-channel", username: "author", display_name: "Author",
      subscribed: true, subscriber_count: 5, avatar_url: null, banner_url: null, description: "",
    };

    const authenticated = render(ReactionButtons, { id, user, returnTo, initial });
    assert.match(authenticated, /aria-label="Нравится, 23" aria-pressed="false"/);
    assert.match(authenticated, /aria-label="Не нравится" aria-pressed="true"/);
    const guest = render(ReactionButtons, { id, user: null, returnTo, initial: { ...initial, my_reaction: null } });
    assert.match(guest, new RegExp(`href="/login\\?next=%2Fwatch%2F${id}"`));
    assert.match(guest, /Войти, чтобы оценить: Нравится, 23/);

    assert.equal(render(SubscribeButton, { user: { ...user, channel_id: channel.id }, channel, returnTo }), "");
    assert.match(render(SubscribeButton, { user, channel, returnTo }), />Отписаться<\/button>/);
    assert.match(render(SubscribeButton, { user: null, channel, returnTo: "/channel/author" }),
      /href="\/login\?next=%2Fchannel%2Fauthor"/);

    const discussion = render(Comments, { videoId: id, count: 12, user: null });
    assert.match(discussion, />12 комментариев<\/h2>/);
    assert.match(discussion, /Войти, чтобы комментировать/);
    assert.doesNotMatch(discussion, /<textarea/);
    const composer = render(Comments, { videoId: id, count: 0, user });
    assert.match(composer, /<textarea[^>]*aria-label="Текст комментария"[^>]*rows="1"/);
    assert.doesNotMatch(composer, /Оставить комментарий/);
  } finally {
    await vite.close();
  }
});
