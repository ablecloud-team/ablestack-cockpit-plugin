import React from 'react';
import { Alert, Button, ExpandableSection, Spinner, Modal, ModalHeader, ModalBody, ModalFooter, Progress } from '@patternfly/react-core';
import { requestCubeApi } from '../../services/api/client';
import { useStatusPolling } from '../../hooks/useStatusPolling';

type Task = { job_id: string; kind?: string; status: string; message: string; logs: string[]; created_at: string; cancellable?: boolean };
const EMPTY: Task[] = [];
const fetchTasks = async () => (await requestCubeApi<{ jobs: Task[] }>('/api/v1/cube/_tasks')).jobs;
const CCVM_IMAGE_PROGRESS = /^(CCVM 이미지를 RBD로 변환|CCVM 이미지 GFS2 복사|CCVM 이미지 로컬 볼륨 복사) · (100|[1-9]?\d)% · (경과 .+)$/;

function splitTaskLogs(task: Task | undefined) {
  const lines: string[] = [];
  let imageProgress: { label: string; percent: number; details: string } | undefined;
  for (const line of task?.logs ?? []) {
    const match = CCVM_IMAGE_PROGRESS.exec(line);
    if (match) {
      const [, label, percent, timing] = match;
      imageProgress = { label, percent: Number(percent), details: `${percent}% · ${timing}` };
    } else {
      lines.push(line);
    }
  }
  return { imageProgress, logText: lines.join('\n') || (imageProgress ? '' : task?.message ?? '') };
}

export default function TaskProgress({ hideSucceeded = false }: { hideSucceeded?: boolean } = {}) {
  const { data, refresh } = useStatusPolling({ fetcher: fetchTasks, fallback: EMPTY, intervalMs: 2000, retainPreviousOnError: true });
  const [expanded, setExpanded] = React.useState(true);
  const [expandedFailure, setExpandedFailure] = React.useState('');
  const [dismissed, setDismissed] = React.useState('');
  const [confirmTask, setConfirmTask] = React.useState<Task | null>(null);
  const [stopping, setStopping] = React.useState(false);
  const [stopError, setStopError] = React.useState('');
  const logRef = React.useRef<HTMLPreElement>(null);
  const stop = async () => {
    if (!confirmTask || stopping) return;
    setStopping(true); setStopError('');
    try {
      await requestCubeApi('/api/v1/cube/_tasks/' + confirmTask.job_id + '/cancel', { method: 'POST' });
      setConfirmTask(null); refresh();
    } catch (error) {
      setStopError(error instanceof Error ? error.message : '작업 중단 요청에 실패했습니다.');
    } finally { setStopping(false); }
  };
  const task = data.find((item) => ['queued', 'running', 'cancelling'].includes(item.status)) || data[0];
  const centerFailure = task?.kind === 'center-bootstrap' && task.status === 'failed';
  const logsExpanded = centerFailure ? expandedFailure === task.job_id : expanded;
  const visible = Boolean(task && task.job_id !== dismissed && !(hideSucceeded && task.status === 'succeeded'));
  const { imageProgress, logText } = splitTaskLogs(task);
  React.useLayoutEffect(() => {
    if (visible && logsExpanded && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [visible, logsExpanded, task?.job_id, logText]);
  if (!task || !visible) return null;
  const running = ['queued', 'running', 'cancelling'].includes(task.status);
  return <><Alert isInline variant={running ? 'info' : task.status === 'failed' ? 'danger' : task.status === 'cancelled' ? 'warning' : 'success'}
    title={task.message} actionLinks={!running
      ? <Button variant="link" onClick={() => setDismissed(task.job_id)}>닫기</Button>
      : task.cancellable ? <Button variant="link" isDisabled={task.status === 'cancelling' || stopping}
          onClick={() => { setStopError(''); setConfirmTask(task); }}>{task.status === 'cancelling' ? '중단 요청됨' : '작업 중단'}</Button> : undefined}>
    {running && (!imageProgress || imageProgress.percent === 100) && <Spinner size="sm" aria-label="작업 진행 중" />}
    {imageProgress && <Progress size="sm" title={imageProgress.label} value={imageProgress.percent}
      label={imageProgress.details} valueText={imageProgress.details}
      variant={imageProgress.percent === 100 ? 'success' : undefined} />}
    {logText && <ExpandableSection toggleTextExpanded="로그 숨기기" toggleTextCollapsed="로그 표시"
      isExpanded={logsExpanded} onToggle={(_, value) => {
        if (centerFailure) setExpandedFailure(value ? task.job_id : '');
        else setExpanded(value);
      }}>
      <pre ref={logRef} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: '20rem', overflow: 'auto' }}>{logText}</pre>
    </ExpandableSection>}
  </Alert>
    <Modal isOpen={Boolean(confirmTask)} variant="small" aria-label="실행 중인 작업 중단"
      onClose={() => { if (!stopping) setConfirmTask(null); }}>
      <ModalHeader title="실행 중인 작업 중단" />
      <ModalBody>
        <p>{confirmTask?.message}</p>
        <Alert isInline variant="warning" title="구성 작업을 중단하시겠습니까?">
          실행 중인 명령을 종료합니다. 이미 적용된 설정은 되돌리지 않습니다. 중단 후 로그와 실제 구성 상태를 확인하고 다시 시도해 주세요.
        </Alert>
        {stopError && <Alert isInline variant="danger" title="중단 요청 실패">{stopError}</Alert>}
      </ModalBody>
      <ModalFooter>
        <Button variant="danger" onClick={stop} isDisabled={stopping} isLoading={stopping}>작업 중단</Button>
        <Button variant="link" onClick={() => setConfirmTask(null)} isDisabled={stopping}>계속 진행</Button>
      </ModalFooter>
    </Modal>
  </>;
}
