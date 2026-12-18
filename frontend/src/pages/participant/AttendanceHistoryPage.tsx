import { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { AttendanceHistoryItem } from '../../api/types';
import { ParticipantShell } from '../../components/Shells';
import { Alert, Badge, EmptyState } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';

export function AttendanceHistoryPage() {
  const [items, setItems] = useState<AttendanceHistoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadHistory = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ attendance: AttendanceHistoryItem[] }>('/me/attendance');
      setItems(data.attendance);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load attendance history.'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  return (
    <ParticipantShell>
      <div>
        <h1 className="font-headline text-headline-lg text-light-on-surface">Attendance History</h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Complete record of your workshop check-ins and any approved attendance updates.
        </p>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading attendance history...
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon="fact_check"
          title="No attendance records yet"
          description="Checked-in workshop sessions and any attendance corrections will appear here."
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                <th className="py-3 px-4">Session</th>
                <th className="py-3 px-4">Registration Code</th>
                <th className="py-3 px-4">Method</th>
                <th className="py-3 px-4">Time</th>
                <th className="py-3 px-4">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-light-outline-variant font-body text-body-md">
              {items.map((row) => (
                <tr key={row.checkin_id} className="hover:bg-light-surface-container-low/60">
                  <td className="py-3 px-4 font-medium text-light-on-surface">{row.session_title}</td>
                  <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                    {row.registration_code}
                  </td>
                  <td className="py-3 px-4">
                    <Badge variant={row.source === 'volunteer_scan' ? 'info' : 'neutral'}>
                      {row.source === 'volunteer_scan' ? 'Volunteer Check-In' : 'Attendance Correction'}
                    </Badge>
                  </td>
                  <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                    {formatDateTime(row.checked_in_at)}
                  </td>
                  <td className="py-3 px-4">
                    <Badge variant={row.is_active ? 'success' : 'neutral'}>
                      {row.is_active ? 'Present' : 'Updated (Absent)'}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </ParticipantShell>
  );
}
