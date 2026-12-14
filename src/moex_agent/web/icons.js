const icons={
 panel:'M3 4h18v16H3z M9 4v16',plus:'M12 5v14M5 12h14',bookmark:'M6 4Q6 3 8 3H16Q18 3 18 5V21L12 17L6 21Z',
 compare:'M4 20V10h5v10zM15 20V4h5v16z',search:'M20 20L16 16M18 10.5A7.5 7.5 0 1 1 3 10.5A7.5 7.5 0 1 1 18 10.5',
 chat:'M20 11.5A8.5 8.5 0 0 1 8 19.5L3 21l1.5-5A8.5 8.5 0 1 1 20 11.5Z',
 help:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M9 9a3 3 0 0 1 6 0c0 2-3 2-3 4M12 16v.2',
 settings:'M9 3l1-1h4l1 3 3 1 2-.4 2 4-2 2v2l2 2-2 4-3-.6-2 1-1 2h-4l-1-2-2-1-3 .6-2-4 2-2v-2l-2-2 2-4L7 6l2-1ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0',
 database:'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0M4 6v12a8 3 0 1 0 16 0V6M4 12a8 3 0 1 0 16 0',
 down:'M6 9l6 6 6-6',activity:'M2 12h5l3-9 4 18 3-9h5',arrow:'M12 20V4M5 11l7-7 7 7',close:'M5 5l14 14M19 5L5 19',
 sliders:'M3 7h3m5 0h10M6 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M3 17h10m5 0h3m-8 0a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0',
 check:'M4 12l5 5L20 6',file:'M5 3h9l5 5v13H5ZM14 3v6h5M9 13h6m-6 4h4',
 news:'M5 5h16v13a2 2 0 0 1-2 2H5q-3 0-3-3v-8h3m0-4v12m4-8h8m-8 4h8m-8 4h4',
 trades:'M3 7h17l-4-4M21 17H4l4 4',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
 tune:'M4 19l11-11 3 3L7 22ZM11 12l3 3M5 3v6M2 6h6M19 2v4m-2-2h4M19 15v6m-3-3h6',
 download:'M12 3v12M7 10l5 5 5-5M4 16v5h16v-5',chart:'M3 3v18h18M6 15l4-5 4 3 6-8',
 bolt:'M13 2L4 14h7l-1 8 10-13h-8z',box:'M12 2l9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10',
 expand:'M6 18L18 6M8 6h10v10',logout:'M9 4H4v16h5m-1-8h13l-5-5m5 5-5 5'
}
export function icon(name,size=18){
 return '<svg aria-hidden="true" width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[name]+'"/></svg>'
}
