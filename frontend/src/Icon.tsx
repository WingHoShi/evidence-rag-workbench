const icons = {
  chat: 'M4 4h16v12H9l-5 4z',
  history: 'M3 5v5h5 M3 10a9 9 0 1 1 2 8 M12 7v5l3 2',
  folder: 'M3 6h7l2 2h9v12H3z M3 11h18',
  settings: 'M3 7h4m4 0h10M3 17h10m4 0h4 M7 5h4v4H7z M13 15h4v4h-4z',
  file: 'M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6m-6 4h5',
  overview: 'M3 4h7v7H3z M14 4h7v7h-7z M3 15h7v6H3z M14 15h7v6h-7z',
  audit: 'M3 5h18v14H3z M8 12l3 3 5-6',
  report: 'M4 4v16h16 M9 16v-5m5 5V5m5 11V9',
  interview: 'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0z M5 12a7 7 0 0 0 14 0 M12 19v3',
  send: 'M12 20V4 M5 11l7-7 7 7',
}

export function Icon({ name }: { name: keyof typeof icons }) {
  return <svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>
}
