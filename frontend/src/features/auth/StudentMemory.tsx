/**
 * StudentMemory —— 学生端「我的记忆」
 *
 * 布局取自 .openmotion/replica/app：顶部统计条、主画布、底部两栏（协作记录 +
 * 六类笔记与写入日志）。图谱复用登录页那一套渲染层（BrandGraph），配色换成学生端
 * 的浅色。
 *
 * 数据说明：统计数字、协作记录、笔记分类和日志全部是**演示数据**，由下面的
 * MOCK_* 表生成，不来自任何真实学生或流程。
 */
import { useEffect, useState } from "react";

import { BrandGraph } from "../brand/BrandGraph";

import "./studentMemory.css";

/** 演示统计：与图谱的节点数、连线数一致 */
const STATS = [
  { label: "笔记", en: "NOTES", value: "1,286" },
  { label: "双链", en: "LINKS", value: "2,308" },
  { label: "协作助手", en: "BOTS", value: "6" },
  { label: "已引笔记", en: "CITED", value: "0" },
] as const;

type FlowEntry = { who: string; color: string; verb: string; file: string };

const MOCK_FLOW: FlowEntry[] = [
  { who: "助教", color: "#5B9DF9", verb: "写入", file: "周三的雨.md" },
  { who: "答辩秘书", color: "#4CC3A5", verb: "读取", file: "傍晚的天台.md" },
  { who: "指导教师", color: "#F0866B", verb: "写入", file: "再等等.md" },
];

const MOCK_ASK = "上次那件事后来怎么样了？";
const MOCK_ANSWER = "还在原地打转，偶尔想起来。";
const MOCK_CHIPS = ["心情", "时刻", "人物", "念头"];

const MOCK_CATS = [
  { zh: "人物", color: "#5B9DF9", count: 132 },
  { zh: "时刻", color: "#5CC2E8", count: 148 },
  { zh: "情绪", color: "#F0866B", count: 121 },
  { zh: "念头", color: "#9C7BEA", count: 136 },
  { zh: "决定", color: "#E5B94A", count: 118 },
  { zh: "约定", color: "#4CC3A5", count: 104 },
  { zh: "天气", color: "#8FA6C9", count: 96 },
  { zh: "物件", color: "#D98BA8", count: 88 },
  { zh: "地方", color: "#A3C46C", count: 112 },
  { zh: "声音", color: "#E8A15C", count: 131 },
];

const MOCK_LOG = [
  { time: "08:00", verb: "读取", cat: "人物", color: "#5B9DF9", file: "林岚.md" },
  { time: "08:05", verb: "写入", cat: "时刻", color: "#5CC2E8", file: "周三的雨.md" },
  { time: "08:09", verb: "读取", cat: "情绪", color: "#F0866B", file: "有点累.md" },
  { time: "08:14", verb: "写入", cat: "念头", color: "#9C7BEA", file: "半夜的念头.md" },
];

export function StudentMemory({ hidden }: { hidden: boolean }) {
  // 面板隐藏时不挂载图谱：画布每帧都在转，隐藏着还跑会白烧 CPU。
  const [mounted, setMounted] = useState(!hidden);
  useEffect(() => {
    if (!hidden) setMounted(true);
  }, [hidden]);

  return (
    <section className="student-memory-panel" id="student-panel-memory" role="tabpanel"
      aria-labelledby="student-tab-memory" tabIndex={0} hidden={hidden}>
      <header className="student-memory-lede">
        <div className="student-memory-brand">
          <h2>我的记忆</h2>
          <p>演示数据 · 展示图谱节点与关联的信息结构</p>
        </div>
        <dl className="student-memory-stats">
          {STATS.map(stat => (
            <div className="student-memory-stat" key={stat.en}>
              <dt>{stat.label}<em>{stat.en}</em></dt>
              <dd>{stat.value}</dd>
            </div>
          ))}
        </dl>
      </header>

      <div className="student-memory-stage">
        {mounted ? <BrandGraph className="student-memory-graph" fragmentCount={0} /> : null}
      </div>

      <footer className="student-memory-deck">
        <section className="student-memory-pane">
          <div className="student-memory-pane-head"><span>协作助手 → 笔记库</span><span className="dim">协作记录</span></div>
          <ul className="student-memory-flow">
            {MOCK_FLOW.map(entry => (
              <li key={entry.file}>
                <span className="who"><i style={{ background: entry.color }} />{entry.who}</span>
                <span className="file">{entry.file}</span>
                <span className="verb">{entry.verb}</span>
              </li>
            ))}
          </ul>
          <div className="student-memory-qa">
            <p className="ask">{MOCK_ASK}</p>
            <div className="answer">
              <div className="who"><b>墨印助手</b><span className="tally">引用 0 条</span></div>
              <p className="line">{MOCK_ANSWER}</p>
              <div className="chips">
                {MOCK_CHIPS.map(chip => <span className="chip" key={chip}>{chip}</span>)}
              </div>
            </div>
          </div>
        </section>

        <section className="student-memory-pane">
          <div className="student-memory-pane-head"><span>笔记库 / 十类</span><span className="dim">十类笔记</span></div>
          <div className="student-memory-cats">
            {MOCK_CATS.map(cat => (
              <div className="cat" key={cat.zh}>
                <i style={{ background: cat.color }} />
                <span>{cat.zh}</span>
                <em>{cat.count}</em>
              </div>
            ))}
          </div>
          <div className="student-memory-log">
            <div className="log-title">实时写入日志</div>
            <ul>
              {MOCK_LOG.map(line => (
                <li key={line.file}>
                  <span className="t">{line.time}</span>
                  <span className="v">{line.verb}</span>
                  <span className="p"><span style={{ color: line.color }}>{line.cat}</span> / {line.file}</span>
                </li>
              ))}
            </ul>
          </div>
        </section>
      </footer>
    </section>
  );
}
