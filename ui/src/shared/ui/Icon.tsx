const PATHS = {
  layers: "M12 3 3 8l9 5 9-5-9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5",
  pencil: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z",
  plus: "M12 5v14M5 12h14",
  chevronDown: "m6 9 6 6 6-6",
  chevronLeft: "m15 6-6 6 6 6",
  chevronRight: "m9 6 6 6-6 6",
  graph: "M8.00 6.00a2.00 2.00 0 1 0 -4.00 0a2.00 2.00 0 1 0 4.00 0M18.80 5.00a1.80 1.80 0 1 0 -3.60 0a1.80 1.80 0 1 0 3.60 0M14.40 12.00a2.40 2.40 0 1 0 -4.80 0a2.40 2.40 0 1 0 4.80 0M5.80 18.00a1.80 1.80 0 1 0 -3.60 0a1.80 1.80 0 1 0 3.60 0M21.00 15.00a2.00 2.00 0 1 0 -4.00 0a2.00 2.00 0 1 0 4.00 0M13.60 21.00a1.60 1.60 0 1 0 -3.20 0a1.60 1.60 0 1 0 3.20 0M7.41 7.41L10.30 10.30M15.95 6.46L13.39 10.05M14.21 12.95L17.16 14.21M12.00 14.40L12.00 19.40M10.08 13.44L5.44 16.92M7.99 5.82L15.21 5.16",
  chat: "M21 12a8 8 0 0 1-11.8 7L4 20l1.1-4.4A8 8 0 1 1 21 12Z",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-8 9a8 8 0 0 1 16 0",
  logout: "M15 17l5-5-5-5M20 12H9M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h6",
  search: "m21 21-4.3-4.3M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0Z",
  send: "M22 2 11 13M22 2l-7 20-4-9-9-4 20-7Z",
  check: "m5 12 5 5L20 7",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm7.4-3a7.4 7.4 0 0 0-.1-1.3l2-1.6-2-3.4-2.4 1a7.5 7.5 0 0 0-2.2-1.3L14.300 3h-4l-.4 2.4a7.5 7.5 0 0 0-2.200 1.300l-2.400-1-2 3.400 2 1.600a7.400 7.400 0 0 0 0 2.600l-2 1.600 2 3.400 2.400-1a7.500 7.500 0 0 0 2.200 1.300l.4 2.400h4l.4-2.400a7.500 7.500 0 0 0 2.200-1.300l2.400 1 2-3.400-2-1.600c.1-.4.100-.9.100-1.300Z",
} as const;

export type IconName = keyof typeof PATHS;

/** Small stroke icons. Decorative: the control that holds one always has its own text or aria-label. */
export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={PATHS[name]} />
    </svg>
  );
}
