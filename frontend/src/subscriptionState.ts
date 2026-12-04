import { createContext } from "react";

export const SubscriptionChanged = createContext<() => void>(() => {});
