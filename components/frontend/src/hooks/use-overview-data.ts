import { useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import { summarizeDemand } from '../lib/demand-calculations'
import { demandAt, fetchDemand } from '../services/demand'
import type { DateRange } from '../types/time'

/** One summary supplies every Overview metric, chart, ranking, and map value. */
export function useOverviewData(range: DateRange, asOf: string, generation: number) {
  return useQuery({
    queryKey: ['demand', 'summary', range.startDate, range.endDate, generation],
    queryFn: ({ signal }) => fetchDemand(range, signal),
    select: useCallback((data: Awaited<ReturnType<typeof fetchDemand>>) =>
      summarizeDemand(demandAt(data, asOf), range, asOf), [range, asOf]),
    staleTime: Infinity,
    retry: 1,
  })
}
