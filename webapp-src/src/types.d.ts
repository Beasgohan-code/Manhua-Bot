// Minimal ambient declarations for the animation libraries (their own
// typings are incomplete). The app code itself is fully typed; these two
// are treated as black-box effect engines. This file is intentionally a
// global script (no imports/exports) so the declarations are ambient.
declare module 'animejs' {
  const anime: any;
  export default anime;
}

declare module '@mojs/core' {
  const mojs: any;
  export default mojs;
}

/** The slice of the Telegram WebApp API this app uses. */
interface TelegramWebAppLike {
  initData: string;
  ready(): void;
  expand(): void;
  openLink(url: string): void;
  HapticFeedback?: {
    notificationOccurred(kind: string): void;
    selectionChanged(): void;
    impactOccurred(style: string): void;
  };
}

interface Window {
  Telegram?: { WebApp?: TelegramWebAppLike };
}
