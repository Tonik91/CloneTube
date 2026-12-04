import { useContext, useRef, useState } from "react";
import { errorMessage, hasStatus, setSubscription, updateReaction } from "./api";
import type { Channel, Reaction, Reactions, Subscription, User } from "./api";
import { Icon } from "./Icon";
import { Link, authUrl } from "./navigation";
import { SubscriptionChanged } from "./subscriptionState";

type SessionActions = {
  user: User | null;
  returnTo: string;
  onSessionExpired: () => void;
};

export function SubscribeButton({ channel, user, returnTo, onSessionExpired, onChange }: SessionActions & {
  channel: Channel;
  onChange: (state: Subscription) => void;
}) {
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState("");
  const notifySubscriptionChanged = useContext(SubscriptionChanged);

  async function toggle() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setProblem("");
    try {
      const state = await setSubscription(channel.username, !channel.subscribed);
      notifySubscriptionChanged();
      onChange(state);
    } catch (error) {
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(hasStatus(error, 404) ? "Канал недоступен." : errorMessage(error));
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  if (user?.channel_id === channel.id) return null;
  if (!user) return <Link className="button button-primary" href={authUrl("login", returnTo)}>Подписаться</Link>;
  return <div className="subscribe-action">
    <button className={`button ${channel.subscribed ? "button-subtle" : "button-primary"}`}
      type="button" disabled={pending} onClick={toggle}>
      {channel.subscribed ? "Отписаться" : "Подписаться"}
    </button>
    {problem && <p className="feedback inline-error" role="alert">{problem}</p>}
  </div>;
}

export function ReactionButtons({ id, initial, user, returnTo, onSessionExpired, onAccessChange }: SessionActions & {
  id: string;
  initial: Reactions;
  onAccessChange: () => void;
}) {
  const busy = useRef(false);
  const [reaction, setReaction] = useState(initial);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState("");

  async function choose(kind: Reaction) {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setProblem("");
    try {
      setReaction(await updateReaction(id, reaction.my_reaction === kind ? null : kind));
    } catch (error) {
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        setProblem(errorMessage(error));
        if (hasStatus(error, 404)) onAccessChange();
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  const login = authUrl("login", returnTo);
  return <div className="reaction-action">
    <div className="reaction-group" role="group" aria-label="Реакция на видео">
      {(["LIKE", "DISLIKE"] as const).map((kind) => {
        const like = kind === "LIKE";
        const label = like ? "Нравится" : "Не нравится";
        const icon = <><Icon name={like ? "like" : "dislike"} />
          {like && <span>{reaction.like_count.toLocaleString("ru-RU")}</span>}</>;
        const name = like ? `${label}, ${reaction.like_count.toLocaleString("ru-RU")}` : label;
        return user
          ? <button key={kind} className="button reaction-button" type="button" disabled={pending}
            aria-label={name} aria-pressed={reaction.my_reaction === kind} onClick={() => choose(kind)}>{icon}</button>
          : <Link key={kind} className="button reaction-button" href={login} aria-label={`Войти, чтобы оценить: ${name}`}>{icon}</Link>;
      })}
    </div>
    {problem && <p className="feedback inline-error" role="alert">{problem}</p>}
  </div>;
}
