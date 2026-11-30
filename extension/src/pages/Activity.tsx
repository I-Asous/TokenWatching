import type { HistoryData } from "../hooks/useHistoryData";
import type { PromptActivity } from "../types";
import History from "./History";
import Stats from "./Stats";

export default function Activity({ userId, history, onReoptimize }: {
  userId: string;
  history: HistoryData;
  onReoptimize: (item: PromptActivity) => void;
}) {
  return <main className="view activity-workspace">
    <Stats userId={userId} history={history} />
    <History userId={userId} history={history} onReoptimize={onReoptimize} />
  </main>;
}
