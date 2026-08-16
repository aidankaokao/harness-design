/**
 * 逐字散入的文字。
 *
 * 只有在文字**掛載後才改變**時才播動畫——重新整理頁面時所有標題都跑一次，那不是驚喜
 * 是雜訊。所以第一次渲染一律安靜，之後變了才動。
 */
import { useEffect, useRef, useState } from "react";


const STAGGER_MS = 28;
/** 太長的標題逐字排下去會拖很久，超過就一起進場。 */
const MAX_STAGGERED = 24;

export function ScatterText({
  text,
  className,
}: {
  text: string;
  className?: string;
}) {
  const previous = useRef<string | null>(null);
  const [animating, setAnimating] = useState(false);

  useEffect(() => {
    const changed = previous.current !== null && previous.current !== text;
    previous.current = text;
    if (!changed) return;
    setAnimating(true);
    const timer = window.setTimeout(
      () => setAnimating(false),
      600 + Math.min(text.length, MAX_STAGGERED) * STAGGER_MS,
    );
    return () => window.clearTimeout(timer);
  }, [text]);

  if (!animating) return <span className={className}>{text}</span>;

  return (
    // aria-label + aria-hidden：拆成一堆 span 之後，螢幕閱讀器會把每個字當成獨立的
    // 東西唸。給整體一個標籤，把碎片藏起來。
    <span className={className} aria-label={text}>
      {Array.from(text).map((char, index) => (
        <span
          key={`${index}-${char}`}
          aria-hidden
          className="scatter-char"
          style={scatter(index)}
        >
          {char}
        </span>
      ))}
    </span>
  );
}

/**
 * 每個字的起始偏移與延遲。
 *
 * CSS 沒有隨機數，而真的用 `Math.random()` 會讓同一個標題每次重繪都不一樣（React
 * 重跑 render 就變）。用 index 餵一個便宜的雜湊：看起來夠亂，而且**同一個字永遠得到
 * 同一個方向**。
 */
function scatter(index: number): React.CSSProperties {
  const noise = Math.sin(index * 12.9898) * 43758.5453;
  const angle = (noise - Math.floor(noise)) * Math.PI * 2;
  return {
    "--dx": `${Math.cos(angle) * 10}px`,
    "--dy": `${Math.sin(angle) * 10 - 2}px`,
    animationDelay: `${Math.min(index, MAX_STAGGERED) * STAGGER_MS}ms`,
  } as React.CSSProperties;
}

/** 側邊欄與標題列共用的顯示名稱：有名字就用，沒有就退回 id。 */
export function sessionLabel(one: { id: string; title: string | null }): string {
  return one.title || one.id;
}
