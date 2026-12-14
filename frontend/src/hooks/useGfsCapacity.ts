import React from "react";
import { checkGfsCapacity, type GfsCapacity, type GfsCapacityRequest } from "../services/api/gfs-manage";

export function useGfsCapacity(selection: GfsCapacityRequest | null) {
    const [result, setResult] = React.useState<{ selection: GfsCapacityRequest; capacity?: GfsCapacity; error?: string }>();
    React.useEffect(() => {
        if (!selection) {
            setResult(undefined);
            return;
        }
        let active = true;
        void checkGfsCapacity(selection).then((capacity) => {
            if (active) setResult({ selection, capacity });
        }).catch((error: unknown) => {
            if (active) setResult({ selection, error: error instanceof Error ? error.message : "GFS2 용량을 확인하지 못했습니다." });
        });
        return () => { active = false; };
    }, [selection]);

    const current = result?.selection === selection ? result : undefined;
    const capacity = current?.capacity;
    const limit = capacity?.max_filesystem_size_tb;
    const estimate = capacity?.estimated_size_bytes;
    const details = limit == null ? "" : `파일시스템당 최대 ${limit} TB` + (estimate == null ? "" :
        ` · 예상 용량 ${new Intl.NumberFormat("ko-KR", { maximumSignificantDigits: 6 }).format(estimate / 1e12)} TB`);
    const error = current?.error || (capacity?.allowed === false ? `${details}. 제한을 초과합니다.` : "");
    return { details, error, pending: selection !== null && !current };
}
