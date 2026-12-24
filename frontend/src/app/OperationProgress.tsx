export function OperationProgress({ percent, active }: { percent?: number; active: boolean }) {
  return <div className="ved-operation-progress" role="progressbar" aria-label="Прогресс задания"
    aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} data-active={active}>
    <span className="ved-operation-progress-fill" style={percent === undefined ? undefined : { width: `${percent}%` }} />
  </div>;
}
