import { useState } from "react";
import { Card } from "antd";
import { useJournal } from "./Journal";
import { type Job } from "../api";
import { PageHeader } from "../app/PageHeader";
import { Operations } from "./Operations";

export function HistoryPage({
  onCleared,
}: {
  onCleared: (deletedIds: string[]) => void;
}) {
  const [revision, setRevision] = useState(0);

  const journal = useJournal<Job>("/api/journals/general", "операций", result => {
    onCleared(result.deleted_ids ?? []);
    setRevision(value => value + 1);
  });

  return (
    <div className="history-page">
      <PageHeader
        title="История операций"
        action={journal.actions}
      />
      <Card className="operations-card">
        <Operations key={revision} journal={journal} />
      </Card>
    </div>
  );
}
