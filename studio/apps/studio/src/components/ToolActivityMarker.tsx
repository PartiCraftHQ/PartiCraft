import { getToolBaseName } from './toolActivityLabels';
import type { ToolActivityStatus } from './toolActivityStatus';

// Drafting symbols use optically simplified paths below 20px.
const symbols = {
  // Dual-lobe tangent-arc brain rendered on the unified 32x32 optical grid.
  think: (
    <>
      <path d="M16 23.35V6.71" />
      <path d="M20.2 16.95A5.84 5.34 0 0 1 16 11.83A5.84 5.34 0 0 1 11.8 16.95" />
      <path d="M23.84 8.63A4.2 3.84 0 1 0 16 6.71A4.2 3.84 0 1 0 8.16 8.63" />
      <path d="M24.4 6.87A5.6 5.12 0 0 1 27.93 14.26" />
      <path d="M7.6 6.87A5.6 5.12 0 0 0 4.07 14.26" />
      <path d="M24.4 23.35A5.6 5.12 0 0 0 27.2 13.8" />
      <path d="M7.6 23.35A5.6 5.12 0 0 1 4.8 13.8" />
      <path d="M27.15 22.69A5.6 5.12 0 1 1 16 23.35A5.6 5.12 0 1 1 4.85 22.69" />
    </>
  ),
  // Clean linear feather/quill for writing documents, reports, and Markdown files.
  write: (
    <>
      <path d="M26.5 4.5C19.5 4.8 13.8 8.2 10.2 14.2L8.6 19.8L14.2 18.2C20.2 14.6 24.4 9.8 26.5 4.5Z" />
      <path d="M5.5 26.5L21 11" />
      <path d="M13 13.5H17.5M16.5 9.5H21" />
      <path d="M12.5 26.5H26.5" />
    </>
  ),
  // Architectural terminal frame with `>_` prompt for Python/script/command execution.
  script: (
    <>
      <rect x="3.5" y="5.5" width="25" height="21" rx="2" />
      <path d="M3.5 10.5H28.5" />
      <path d="M8.5 15.5L13 19L8.5 22.5" />
      <path d="M15.5 22.5H23" />
    </>
  ),
  // Drafting compass reserved strictly for CAD geometric drafting & feature modeling tools.
  compass: (
    <>
      <path d="M15.78 2.1V5.26" />
      <circle cx="15.78" cy="8.95" r="3.61" />
      <path
        stroke="none"
        fill="currentColor"
        fillRule="evenodd"
        d="M12.84 10.13L5.36 24.33L4.93 28.72Q4.97 29.39 5.52 28.66L8.01 25.42L14.83 11.47ZM17.01 11.74 23.31 25.71 26.21 28.6 25.99 24.55 19.32 10.04Z"
      />
      <path d="M9.44 16.77Q15.99 20.91 22.27 16.77M15.78 16.48V20.6" />
      <path strokeWidth="1.72" d="M11.92 28.49C18.53 28.34 24.93 25.71 28.94 21.57" />
    </>
  ),
  // Vertical step timeline symbol for general tool activity & history headers.
  work: (
    <>
      <circle cx="7.5" cy="8.2" r="2.3" />
      <circle cx="7.5" cy="16.0" r="2.3" />
      <circle stroke="none" fill="currentColor" cx="7.5" cy="23.8" r="2.2" />
      <path d="M7.5 10.6V13.6M7.5 18.4V21.5" />
      <path d="M13.5 8.2H26.8M13.5 16.0H23.2M13.5 23.8H27.5" />
    </>
  ),
  read: (
    <>
      <path d="M8.25 3.4H25.1a3.3 3.3 0 0 1 3.3 3.3v1.91h-6.6M5 17.57V6.65A3.25 3.25 0 0 1 8.25 3.4M21.8 24.8V6.7a3.3 3.3 0 0 1 3.3-3.3M18.45 28.15H6.1a3.73 3.73 0 0 1-3.73-3.73v-2.05H15.1v2.43a3.35 3.35 0 0 0 6.7 0M9.3 9.15h7.98M9.3 13.46h7.98M9.3 17.77h3.81" />
    </>
  ),
  boundary: (
    <>
      <path d="M3 18.3H29M5.8 18.44 2.88 22.7M12.42 18.44 7.79 25.09M19.08 18.44 14.49 25.09M25.75 18.44 21.18 25.09M4.18 6.86C10.25 6.86 10.44 11.35 16.49 11.35H27.51M22.89 7.5 27.51 11.35 22.89 15.11" />
    </>
  ),
  mesh: (
    <>
      <path d="M7.12 3.61Q17.34 6.47 26.47 3.6C24.75 10.78 26.6 17.69 29.43 23.51Q16.19 29.33 2.42 25.67C5.36 18.04 7.17 11.08 7.12 3.61Z M17.14 5.1Q16.63 16.61 15.17 26.95M5.79 14.04Q16.12 16.81 25.98 13.26 M16.18 20.95Q21.63 20.68 27.13 18.08 M21.44 14.42Q21.59 20.86 22.47 25.84" />
    </>
  ),
  solve: (
    <>
      <rect x="7.5" y="7.5" width="17" height="17" rx="2.4" />
      <path d="M11.5 3.6V7.5M16 3.6V7.5M20.5 3.6V7.5" />
      <path d="M11.5 24.5V28.4M16 24.5V28.4M20.5 24.5V28.4" />
      <path d="M3.6 11.5H7.5M3.6 16H7.5M3.6 20.5H7.5" />
      <path d="M24.5 11.5H28.4M24.5 16H28.4M24.5 20.5H28.4" />
      <path d="M10.8 16.0H12.9L14.6 12.2L17.4 19.8L19.1 16.0H21.2" />
    </>
  ),
  model: (
    <>
      <path d="M3.03 8.5 13.93 2.67 21.72 6.96V13.42L28.97 17.26V22.66L18.02 28.58 3.03 20.29ZM3.03 8.5 10.89 12.77 21.72 6.96M10.89 12.77V19.08L18.02 22.96 28.97 17.26M10.89 19.08 21.72 13.42M18.02 22.96V28.58" />
    </>
  ),
  seed: (
    <>
      <path d="M2.67 4.43H29.28L20.05 14.01V16.23L11.93 18.09V14.01ZM7.58 9.43H24.03" />
      <circle stroke="none" fill="currentColor" cx="12.65" cy="22.23" r="1.78" />
      <circle stroke="none" fill="currentColor" cx="19.24" cy="20.85" r="1.55" />
      <circle stroke="none" fill="currentColor" cx="7.5" cy="27.54" r="1.83" />
      <circle stroke="none" fill="currentColor" cx="16.18" cy="27.11" r="1.76" />
      <circle stroke="none" fill="currentColor" cx="24.38" cy="26.7" r="1.8" />
    </>
  ),
  water: (
    <>
      <path d="M2.91 4.48H26.84L24.95 24.5A3.7 3.7 0 0 1 21.2 27.86H10.56A3.53 3.53 0 0 1 6.98 24.52L5.62 8.15ZM6.53 15.91C12.99 11.63 18.34 20.49 25.82 14.44M21.44 9.71H26.08M20.43 21.53H25.05" />
    </>
  ),
  locate: (
    <>
      <path d="M15.93 2.7V7.15M15.93 7.15 21.27 12.25 15.93 22.35 10.6 12.25ZM10.78 12.25H21.12 M8.59 17.27 2.43 20.93 15.92 28.36 29.43 20.93 23.31 17.27" />
      <path stroke="none" fill="currentColor" fillRule="evenodd" d="M16 12.08V21.12L19.86 12.08Z" />
    </>
  ),
  scope: (
    <>
      <path d="M2.57 9.31H29.57V14.21H2.57ZM5.39 14.27V26.93L10.12 23.25V14.27M22.39 14.27V26.93L17.61 23.25V14.27M5.39 9.1V3.41L8.85 6.23V9.1M22.39 9.1V3.41L18.9 6.23V9.1M12.97 9.54V11.52" />
    </>
  ),
  adjust: (
    <>
      <path d="M5.74 22.49C-1.32 13.63 4.98 3.31 15.99 3.31S33.23 13.63 26.24 22.49M5.24 27.9H26.75M16 3.88V7.18M6.32 8.49 8.85 10.67M25.63 8.49 23.04 10.67" />
      <circle cx="15.78" cy="18.55" r="3.28" />
      <path
        stroke="none"
        fill="currentColor"
        fillRule="evenodd"
        d="M17.35 15.67 23.54 12.4 18.96 18.87Z"
      />
    </>
  ),
  compare: (
    <>
      <path d="M4.29 17.82 2.45 9.72A1.63 1.63 0 0 1 3.49 7.76L17.44 2.68A1.86 1.86 0 0 1 19.87 3.8L20.16 4.5M7.37 16.21 6.62 12.28A1.82 1.82 0 0 1 8.19 10.15L23.61 7.42A1.79 1.79 0 0 1 25.71 9.01L25.84 10.23" />
      <rect x="9.11" y="13.3" width="20.15" height="14.83" rx="1.99" />
      <path d="M13.53 18.45H24.71M13.53 22.98H19.12" />
    </>
  ),
  find: (
    <>
      <path d="M13.04 24.26H6.2a2.86 2.86 0 0 1-2.87-2.86V9.04a2.86 2.86 0 0 1 2.87-2.86h5.34l2.36 3.1h10.39M7.98 14.33H12" />
      <circle cx="20.12" cy="18.45" r="5.74" />
      <path d="m24.12 22.72 4.66 4.72" />
    </>
  ),
  web: (
    <>
      <path d="M12.9 22.6A9.4 9.4 0 1 1 22.5 14.3" />
      <path d="M3.9 13.2H22.3" />
      <path d="M13.2 3.8C9.4 6.4 9.4 20.0 13.2 22.6" />
      <path d="M13.2 3.8C16.2 6.0 16.9 12.0 15.5 16.6" />
      <circle cx="21.5" cy="21.3" r="4.6" />
      <path d="M24.8 24.6L28.5 28.3" />
    </>
  ),
  check: (
    <>
      <path d="M10.28 4.41H8.07A3.02 3.02 0 0 0 5.05 7.43V24.98A3.02 3.02 0 0 0 8.07 28H21.39A3.02 3.02 0 0 0 24.41 24.98V19.86M19.23 4.41H21.39A3.02 3.02 0 0 1 24.41 7.43V8.82" />
      <rect x="10.28" y="2.35" width="8.95" height="4.6" rx="1.44" />
      <path d="M9.95 16.57 14.89 21.45 27.82 10.68M10.15 11.16H15.12" />
    </>
  ),
  chart: (
    <>
      <path d="M3.93 4.9V26.06H28M7.92 20.46Q12.32 20.46 14.9 15.48M17.89 10.61C20.17 6.02 22.75 5.36 27.32 5.36M16.31 18.95V21.82" />
      <circle cx="16.31" cy="12.98" r="2.84" />
    </>
  ),
  result: (
    <>
      <path d="M2.83 7.47 11.12 3.67 20.05 7.09 29.21 3.67V24.59L20.05 28.27 11.12 24.89 2.83 28.27ZM11.12 3.67V9.57M11.12 20.41V24.89M20.05 7.09V12.09M20.05 22.6V28.27M3.04 17.21C8.81 10.08 13.7 13.37 17.8 16.38C21.21 19.05 25.79 18.09 29.11 12.93" />
    </>
  ),
  save: (
    <>
      <path d="M3.21 13.21V25.12Q3.21 27.71 5.91 27.71H26.08Q28.79 27.71 28.79 25.12V13.21H21.36L19.96 16.54H12.04L10.64 13.21ZM6.14 13.1 7.7 5.24A1.81 1.81 0 0 1 9.6 3.71H22.4A1.81 1.81 0 0 1 24.3 5.24L25.86 13.1M11.78 8.15H20.22M13.18 22.03H18.84" />
    </>
  ),
  send: (
    <>
      <path d="M8.43 4.78H24.62V14.29 M5.28 9.48H19.41V16.29M15.67 23.13H6.08Q3.43 23.13 3.43 25.57Q3.43 28.1 6.08 28.1H14.27M5.28 9.48V23.15M9.62 14.24H14.8M9.62 18.47H12.04" />
      <path d="M19.19 28.07 28.47 18.75H22.98M28.47 18.75V24.27" />
    </>
  ),
  ask: (
    <>
      <path d="M19.01 20.44C17.03 21.67 15.16 22.18 12.61 22.28L5.61 26.29 6.5 20.16Q2.79 17.82 2.79 13.55C2.79 8.25 7.62 4.32 13.46 4.32 19.43 4.32 24.07 8.11 24.07 13.55M23.56 17.21Q29.41 16.56 29.41 21.31 29.41 23.88 27.06 25.11L27.53 28.42 23.02 26.05Q19.52 26.05 18.18 24.71M8.67 11.14H17.64M8.67 15.32H14.03" />
    </>
  ),
  pause: (
    <>
      <path d="M11.36 2.15H20.64M16 2.15V7.04M4.47 8.24 7.58 11.32M27.53 8.24 24.42 11.32" />
      <circle cx="16" cy="18.01" r="10.99" />
      <path strokeWidth="2.46" d="M13.31 14.36V21.68M18.69 14.36V21.68" />
    </>
  ),
  retry: (
    <>
      <path d="M3.11 10.95 9.27 4.91M3.11 10.95 9.27 17.11M3.46 10.95H20.59a7.92 7.92 0 1 1 0 15.84H12.71M4.33 26.79H7.7M13.58 16.21H20.27a2.66 2.66 0 0 1 0 5.32H8.41" />
    </>
  ),
  alert: (
    <>
      <path d="M7 23.33H25.02L23.83 14.95Q22.51 8.63 16.07 8.63 9.33 8.63 8.12 14.95ZM4.41 27.39H27.59M16.07 1.99V4.29M3.65 6.08 6.29 8.53M28.35 6.08 25.71 8.53M12.58 17.8Q12.97 13.93 15.31 13.57" />
    </>
  ),
  done: (
    <>
      <path d="M6.51 28.65V4.94C14.32 .11 18.5 9.39 27.98 4.31L23.04 12.28 28.04 17.34C18.86 22.28 14.18 13.26 6.51 18.04M2.62 28.65H10.39" />
      <path strokeWidth="1.83" d="M12.31 10.12 15.16 13.12 20.35 8.69" />
    </>
  ),
} as const;
export type WorkSymbol = keyof typeof symbols;
const small: Partial<typeof symbols> = {
  write: (
    <>
      <path d="M26.5 4.5C19.2 4.8 13.6 8.4 10 14.4L8.5 20L14.1 18.5C20.1 14.9 24.4 10 26.5 4.5Z" />
      <path d="M5.5 26.5L20.5 11.5" />
      <path d="M13 26.5H26.5" />
    </>
  ),
  script: (
    <>
      <rect x="3.5" y="5.5" width="25" height="21" rx="2" />
      <path d="M8.5 13L13.5 17L8.5 21" />
      <path d="M16 21H23" />
    </>
  ),
  compass: (
    <>
      <path d="M15.78 2.1V5.26" />
      <circle cx="15.78" cy="8.95" r="3.61" />
      <path
        stroke="none"
        fill="currentColor"
        fillRule="evenodd"
        d="M12.84 10.13L5.36 24.33L4.93 28.72Q4.97 29.39 5.52 28.66L8.01 25.42L14.83 11.47ZM17.01 11.74 23.31 25.71 26.21 28.6 25.99 24.55 19.32 10.04Z"
      />
      <path d="M9.12 17.24Q15.83 20.47 22.47 17.24M15.78 16.48V20.6" />
      <path strokeWidth="2.1" d="M11.92 28.49C18.53 28.34 24.93 25.71 28.94 21.57" />
    </>
  ),
  work: (
    <>
      <circle stroke="none" fill="currentColor" cx="7.2" cy="8.0" r="2.1" />
      <circle stroke="none" fill="currentColor" cx="7.2" cy="16.0" r="2.1" />
      <circle cx="7.2" cy="24.0" r="2.2" />
      <path d="M13.2 8.0H27.0M13.2 16.0H23.0M13.2 24.0H27.0" />
    </>
  ),
  read: (
    <>
      <path d="M8.25 3.4H25.1a3.3 3.3 0 0 1 3.3 3.3v1.91h-6.6M5 17.57V6.65A3.25 3.25 0 0 1 8.25 3.4M21.8 24.8V6.7a3.3 3.3 0 0 1 3.3-3.3M18.45 28.15H6.1a3.73 3.73 0 0 1-3.73-3.73v-2.05H15.1v2.43a3.35 3.35 0 0 0 6.7 0M9.3 10.21h7.98M9.3 15.48h4.08" />
    </>
  ),
  boundary: (
    <>
      <path d="M3 18.3H29M8.4 18.44 3.8 25.09M16.96 18.44 12.38 25.09M25.53 18.44 20.96 25.09M4.18 6.86C10.25 6.86 10.44 10.76 16.49 10.76H27.51M23.21 8.23 27.51 10.76 23.21 14.47" />
    </>
  ),
  solve: (
    <>
      <rect x="7.5" y="7.5" width="17" height="17" rx="2.4" />
      <path d="M12.5 3.5V7.5M19.5 3.5V7.5" />
      <path d="M12.5 24.5V28.5M19.5 24.5V28.5" />
      <path d="M3.5 12.5H7.5M3.5 19.5H7.5" />
      <path d="M24.5 12.5H28.5M24.5 19.5H28.5" />
      <path d="M11.0 16.0H13.0L14.7 12.4L17.3 19.6L19.0 16.0H21.0" />
    </>
  ),
  seed: (
    <>
      <path d="M2.67 4.43H29.28L20.05 14.01V16.23L11.93 18.09V14.01Z" />
      <circle stroke="none" fill="currentColor" cx="12.65" cy="22.23" r="1.78" />
      <circle stroke="none" fill="currentColor" cx="19.24" cy="20.85" r="1.55" />
      <circle stroke="none" fill="currentColor" cx="7.5" cy="27.54" r="1.83" />
      <circle stroke="none" fill="currentColor" cx="16.18" cy="27.11" r="1.76" />
      <circle stroke="none" fill="currentColor" cx="24.38" cy="26.7" r="1.8" />
    </>
  ),
  water: (
    <>
      <path d="M2.91 4.48H26.84L24.95 24.5A3.7 3.7 0 0 1 21.2 27.86H10.56A3.53 3.53 0 0 1 6.98 24.52L5.62 8.15ZM6.53 15.91C12.99 11.63 18.34 20.49 25.82 14.44M21.44 9.71H26.08" />
    </>
  ),
  scope: (
    <>
      <path d="M2.57 9.31H29.57V14.21H2.57ZM5.39 14.27V26.93L10.12 23.25V14.27M22.39 14.27V26.93L17.61 23.25V14.27M5.39 9.1V3.41L8.85 6.23M22.39 9.1V3.41L18.9 6.23" />
    </>
  ),
  find: (
    <>
      <path d="M13.04 24.26H6.2a2.86 2.86 0 0 1-2.87-2.86V9.04a2.86 2.86 0 0 1 2.87-2.86h5.34l2.36 3.1h10.39" />
      <circle cx="20.12" cy="18.45" r="5.74" />
      <path d="m24.12 22.72 4.66 4.72" />
    </>
  ),
  web: (
    <>
      <path d="M12.6 22.6A9.4 9.4 0 1 1 22.5 14.0" />
      <path d="M3.9 13.2H22.2" />
      <path d="M13.2 3.8C9.4 6.4 9.4 20.0 13.2 22.6" />
      <path d="M13.2 3.8C16.1 5.9 16.8 11.6 15.6 16.0" />
      <circle cx="21.6" cy="21.4" r="4.7" />
      <path d="M25.0 24.8L28.5 28.3" />
    </>
  ),
  check: (
    <>
      <path d="M10.28 4.41H8.07A3.02 3.02 0 0 0 5.05 7.43V24.98A3.02 3.02 0 0 0 8.07 28H21.39A3.02 3.02 0 0 0 24.41 24.98V19.86M19.23 4.41H21.39A3.02 3.02 0 0 1 24.41 7.43V8.82" />
      <rect x="10.28" y="2.35" width="8.95" height="4.6" rx="1.44" />
      <path d="M9.95 16.57 14.89 21.45 27.82 10.68" />
    </>
  ),
  save: (
    <>
      <path d="M3.21 13.21V25.12Q3.21 27.71 5.91 27.71H26.08Q28.79 27.71 28.79 25.12V13.21H21.36L19.96 16.54H12.04L10.64 13.21ZM6.14 13.1 7.7 5.24A1.81 1.81 0 0 1 9.6 3.71H22.4A1.81 1.81 0 0 1 24.3 5.24L25.86 13.1M13.18 22.03H18.84" />
    </>
  ),
  send: (
    <>
      <path d="M8.43 4.78H24.62V14.29 M5.28 9.48H19.41V16.29M15.67 23.13H6.08Q3.43 23.13 3.43 25.57Q3.43 28.1 6.08 28.1H14.27M5.28 9.48V23.15M9.62 15.64H14.8" />
      <path d="M19.19 28.07 28.47 18.75H22.98M28.47 18.75V24.27" />
    </>
  ),
  ask: (
    <>
      <path d="M19.01 20.44C17.03 21.67 15.16 22.18 12.61 22.28L5.61 26.29 6.5 20.16Q2.79 17.82 2.79 13.55C2.79 8.25 7.62 4.32 13.46 4.32 19.43 4.32 24.07 8.11 24.07 13.55M23.56 17.21Q29.41 16.56 29.41 21.31 29.41 23.88 27.06 25.11L27.53 28.42 23.02 26.05Q19.52 26.05 18.18 24.71M8.67 13.21H17.64" />
    </>
  ),
};

export function WorkIcon({ name, size = 17 }: { name: WorkSymbol; size?: number }) {
  return (
    <svg
      aria-hidden="true"
      data-work-icon={name}
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      stroke="currentColor"
      strokeWidth={size < 19 ? 2.27 : size < 24 ? 2.13 : size <= 32 ? 2 : 1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {(size < 20 && small[name]) || symbols[name]}
    </svg>
  );
}

const actions = new Map<string, WorkSymbol>([
  ['read', 'read'],
  ['load', 'read'],
  ['load_skill', 'read'],
  ['read_model_receipt', 'read'],
  ['read_project_python_log', 'read'],
  ['get_solver_profile', 'read'],
  ['import_solver_case', 'read'],
  ['fetch_web_page', 'read'],
  ['get_engineering_context', 'read'],
  ['get_precision_cad_document', 'read'],
  ['load_tool_schemas', 'read'],
  ['set_surface_boundary', 'boundary'],
  ['create_cartesian_grid', 'mesh'],
  ['mesh_precision_cad_geometry', 'mesh'],
  ['submit_solver_job', 'solve'],
  ['submit_job', 'solve'],
  ['run_simulation', 'solve'],
  ['run_geometry_simulation', 'solve'],
  ['run_native_geometry', 'compass'],
  ['import_native_geometry', 'model'],
  ['create_model', 'model'],
  ['import_geometry', 'model'],
  ['create_precision_cad_model', 'compass'],
  ['create_precision_cad_plate', 'compass'],
  ['move_precision_cad_face', 'compass'],
  ['append_precision_cad_feature', 'compass'],
  ['replace_precision_cad_feature', 'compass'],
  ['replace_precision_cad_model', 'compass'],
  ['get_precision_cad_capabilities', 'compass'],
  ['get_geometry_environment', 'compass'],
  ['create_heightfield_solid', 'model'],
  ['create_fem_model', 'model'],
  ['create_abaqus_input', 'model'],
  ['compose_solver_case', 'model'],
  ['create_region', 'model'],
  ['import_precision_cad_geometry', 'model'],
  ['run_project_python', 'script'],
  ['run_python', 'script'],
  ['execute_python', 'script'],
  ['python', 'script'],
  ['shell', 'script'],
  ['bash', 'script'],
  ['run_command', 'script'],
  ['execute_typescript', 'script'],
  ['run_script', 'script'],
  ['execute_script', 'script'],
  ['fill_geometry_particles', 'seed'],
  ['prepare_particles', 'seed'],
  ['discretize_precision_cad_geometry', 'seed'],
  ['get_precision_cad_selection', 'locate'],
  ['show_region', 'locate'],
  ['get_region', 'locate'],
  ['evaluate_numeric_expressions', 'scope'],
  ['inspect_geometry', 'scope'],
  ['inspect_cad_semantics', 'scope'],
  ['inspect_image', 'scope'],
  ['inspect_project_image', 'scope'],
  ['transform_geometry', 'adjust'],
  ['set_precision_cad_parameter', 'adjust'],
  ['set_workspace_mode', 'adjust'],
  ['set_motion_preview', 'adjust'],
  ['set_result_view', 'adjust'],
  ['configure_compute_environment', 'adjust'],
  ['configure_gpu_rendering', 'adjust'],
  ['search', 'find'],
  ['search_tools', 'find'],
  ['web_search', 'web'],
  ['search_web', 'web'],
  ['find_project_conversations', 'find'],
  ['tree', 'find'],
  ['list_precision_cad_documents', 'find'],
  ['validate_input', 'check'],
  ['validate_solver_input', 'check'],
  ['check_solver_input', 'check'],
  ['check_abaqus_input', 'check'],
  ['inspect_abaqus_input', 'check'],
  ['plot_result_curve', 'chart'],
  ['get_solver_results', 'result'],
  ['get_results', 'result'],
  ['show_solver_result', 'result'],
  ['open_solver_result', 'result'],
  ['show_discretization', 'result'],
  ['show_solver_input_preview', 'result'],
  ['get_solver_job', 'result'],
  ['get_job_status', 'result'],
  ['get_geometry_task', 'result'],
  ['get_discretization_task', 'result'],
  ['get_project_python_task', 'result'],
  ['create_file', 'write'],
  ['update_file', 'write'],
  ['write_file', 'write'],
  ['edit_file', 'write'],
  ['text_editor', 'write'],
  ['docs_tool', 'write'],
  ['write_report', 'write'],
  ['generate_report', 'write'],
  ['create_report', 'write'],
  ['export_report', 'write'],
  ['write_markdown', 'write'],
  ['register_analysis_plan', 'write'],
  ['edit_abaqus_input', 'write'],
  ['capture_view', 'save'],
  ['register_solver_asset', 'save'],
  ['register_engineering_artifact', 'save'],
  ['download_result', 'send'],
  ['download_solver_artifacts', 'send'],
  ['export_result_video', 'send'],
  ['export_precision_cad_geometry', 'send'],
  ['request_decision', 'ask'],
  ['request_model_upgrade', 'ask'],
  ['cancel_job', 'pause'],
  ['cancel_solver_job', 'pause'],
  ['cancel_geometry_task', 'pause'],
  ['cancel_result_export', 'pause'],
  ['cancel_discretization_task', 'pause'],
  ['cancel_project_python_task', 'pause'],
  ['resume_discretization_task', 'retry'],
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function toolSymbol(name: string, args?: unknown): WorkSymbol {
  const baseName = getToolBaseName(name);
  if (baseName === 'text_editor' && isRecord(args) && args.command === 'view') {
    return 'read';
  }
  const direct = actions.get(baseName);
  if (direct) return direct;
  if (/(?:^|_)web_search|search_web(?:$|_)/i.test(baseName)) {
    return 'web';
  }
  if (/(?:^|_)(?:python|script|shell|bash)(?:$|_)/i.test(baseName)) {
    return 'script';
  }
  if (/(?:^|_)(?:report|markdown|document)(?:$|_)/i.test(baseName) && !/^(?:read|get|list|find|search)_/i.test(baseName)) {
    return 'write';
  }
  return 'work';
}

export function ToolActivityMarker({
  status,
  name,
  args,
  recovered,
}: {
  status: ToolActivityStatus;
  name: string;
  args?: unknown;
  recovered?: boolean;
}) {
  return (
    <span aria-hidden="true" data-outcome={status} className="pc-work-marker text-text-secondary">
      <WorkIcon size={16} name={recovered ? 'retry' : status === 'error' ? 'alert' : toolSymbol(name, args)} />
    </span>
  );
}
