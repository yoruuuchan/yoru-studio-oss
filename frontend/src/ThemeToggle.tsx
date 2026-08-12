// Sun/moon icon button for the app bar and the login card corner.
// Shows the icon of the theme you'll switch *to*: moon during akari (click
// to go dark), sun during yoru (click to go light) — matches the console
// design system's iconography for the two themes.

import { useEffect, useState } from 'react';
import { Moon, Sun } from 'lucide-react';
import { getTheme, subscribeTheme, toggleTheme } from './theme';
import type { Theme } from './theme';

interface Props {
  className?: string;
}

function ThemeToggle({ className }: Props) {
  const [theme, setTheme] = useState<Theme>(getTheme);

  useEffect(() => subscribeTheme(setTheme), []);

  const goingDark = theme === 'akari';
  const label = goingDark ? '切换到夜间主题' : '切换到日间主题';
  const Icon = goingDark ? Moon : Sun;

  return (
    <button
      type="button"
      className={`icon-btn${className ? ' ' + className : ''}`}
      onClick={toggleTheme}
      aria-label={label}
      title={label}
    >
      <Icon aria-hidden="true" />
    </button>
  );
}

export default ThemeToggle;
