// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 毛绒图标：和茉莉同一套材质，用在导航、设置页签、卡片头、空状态这类 20 像素以上的地方；
// 按钮里 14 像素的小图标还是 Icon 的线性图。原图在 assets/brand/ui-icons/、kind-icons/，透明底 128 像素。
import approval from "../assets/ui/approval.webp";
import book from "../assets/ui/book.webp";
import chat from "../assets/ui/chat.webp";
import diagram from "../assets/ui/diagram.webp";
import folder from "../assets/ui/folder.webp";
import game from "../assets/ui/game.webp";
import gear from "../assets/ui/gear.webp";
import globe from "../assets/ui/globe.webp";
import idea from "../assets/ui/idea.webp";
import info from "../assets/ui/info.webp";
import list from "../assets/ui/list.webp";
import mail from "../assets/ui/mail.webp";
import memory from "../assets/ui/memory.webp";
import model from "../assets/ui/model.webp";
import notice from "../assets/ui/notice.webp";
import plug from "../assets/ui/plug.webp";
import report from "../assets/ui/report.webp";
import skill from "../assets/ui/skill.webp";
import soul from "../assets/ui/soul.webp";
import target from "../assets/ui/target.webp";
import team from "../assets/ui/team.webp";
import timer from "../assets/ui/timer.webp";
import window_ from "../assets/ui/window.webp";
import code from "../assets/kinds/code.webp";
import data from "../assets/kinds/data.webp";
import general from "../assets/kinds/general.webp";
import media from "../assets/kinds/media.webp";
import proposal from "../assets/kinds/proposal.webp";
import slides from "../assets/kinds/slides.webp";
import solution from "../assets/kinds/solution.webp";
import writing from "../assets/kinds/writing.webp";

const ART = {
  approval, book, chat, diagram, folder, game, gear, globe, idea, window: window_, info, list, mail, memory, model, notice, plug, report, skill,
  soul, target, team, timer, code, data, general, media, proposal, slides, solution, writing,
};
export type ArtName = keyof typeof ART;

export function Art({ name, size = 24 }: { name: ArtName; size?: number }) {
  return <img className="art" src={ART[name]} width={size} height={size} alt="" draggable={false} />;
}

// 技能按名字和说明归类配图：先看名字，名字看不出再看说明；都不像就用星星
const SKILL_ART: [RegExp, ArtName][] = [
  [/流程图|架构图|关系图|示意图|思维导图|diagram|mermaid/i, "diagram"],
  [/头脑风暴|创意|点子|brainstorm/i, "idea"],
  [/游戏|game/i, "game"],
  [/PPT|课件|幻灯|大纲|slide/i, "slides"],
  [/图表|报告|周报|月报|汇报|复盘|report/i, "report"],
  [/表格|Excel|数据|台账|csv/i, "data"],
  [/公文|通知|公告|notice/i, "notice"],
  [/会议|纪要|访谈|meeting/i, "chat"],
  [/审校|校对|合规|核对|审查|review|copyedit/i, "proposal"],
  [/调研|研究|咨询|分析|research/i, "book"],
  [/标书|投标|方案|blueprint|proposal/i, "solution"],
  [/视频|剪辑|口播|音频|video/i, "media"],
  [/邮件|mail/i, "mail"],
  [/网页|代码|开发|脚本|HTML|code/i, "code"],
  [/文件|整理|盘点|Markdown|归档|folder/i, "general"],
  [/写作|文案|稿|文章|公众号|write/i, "writing"],
];

export function skillArt(name: string, description = ""): ArtName {
  for (const text of [name, description]) {
    for (const [re, art] of SKILL_ART) if (re.test(text)) return art;
  }
  return "skill";
}
