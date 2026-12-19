import { Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './auth/AuthContext';
import { RequireAuth, RequireRole } from './auth/RouteGuards';
import { PublicDiscoveryPage } from './pages/public/PublicDiscoveryPage';
import { SessionDetailsPage } from './pages/public/SessionDetailsPage';
import { LoginPage } from './pages/public/LoginPage';
import { StaffLoginPage } from './pages/public/StaffLoginPage';
import { SignupPage } from './pages/public/SignupPage';
import { ActivateAccountPage } from './pages/public/ActivateAccountPage';
import { ForgotPasswordPage } from './pages/public/ForgotPasswordPage';
import { ResetPasswordPage } from './pages/public/ResetPasswordPage';
import { InviteAcceptPage } from './pages/public/InviteAcceptPage';
import { AdminAuditLogsPage } from './pages/admin/AdminAuditLogsPage';
import { AdminCheckinsPage } from './pages/admin/AdminCheckinsPage';
import { AdminCorrectionsPage } from './pages/admin/AdminCorrectionsPage';
import { AdminDashboardPage } from './pages/admin/AdminDashboardPage';
import { AdminEventsPage } from './pages/admin/AdminEventsPage';
import { AdminInvitationsPage } from './pages/admin/AdminInvitationsPage';
import { AdminProfilePage } from './pages/admin/AdminProfilePage';
import { AdminRegistrationsPage } from './pages/admin/AdminRegistrationsPage';
import { AdminSessionsPage } from './pages/admin/AdminSessionsPage';
import { AdminUsersPage } from './pages/admin/AdminUsersPage';
import { AdminVolunteersPage } from './pages/admin/AdminVolunteersPage';
import { RegistrationConfirmationPage } from './pages/participant/RegistrationConfirmationPage';
import { MyRegistrationsPage } from './pages/participant/MyRegistrationsPage';
import { AttendanceHistoryPage } from './pages/participant/AttendanceHistoryPage';
import { VolunteerSessionsPage } from './pages/volunteer/VolunteerSessionsPage';
import { VolunteerCheckinPage } from './pages/volunteer/VolunteerCheckinPage';
import { VolunteerCorrectionsPage } from './pages/volunteer/VolunteerCorrectionsPage';
import { OrganizerOverviewPage } from './pages/organizer/OrganizerOverviewPage';
import { OrganizerEventsPage } from './pages/organizer/OrganizerEventsPage';
import { OrganizerEventFormPage } from './pages/organizer/OrganizerEventFormPage';
import { OrganizerSessionsPage } from './pages/organizer/OrganizerSessionsPage';
import { OrganizerSessionFormPage } from './pages/organizer/OrganizerSessionFormPage';
import { OrganizerCapacityPage } from './pages/organizer/OrganizerCapacityPage';
import { OrganizerRosterPage } from './pages/organizer/OrganizerRosterPage';
import { OrganizerRegistrationDetailsPage } from './pages/organizer/OrganizerRegistrationDetailsPage';
import { OrganizerVolunteersPage } from './pages/organizer/OrganizerVolunteersPage';
import { OrganizerVolunteerAssignmentsPage } from './pages/organizer/OrganizerVolunteerAssignmentsPage';
import { OrganizerCorrectionsPage } from './pages/organizer/OrganizerCorrectionsPage';
import { OrganizerAuditLogsPage } from './pages/organizer/OrganizerAuditLogsPage';

export function App() {
  return (
    <AuthProvider>
      <Routes>
        {/* Public routes */}
        <Route path="/events" element={<PublicDiscoveryPage />} />
        <Route path="/sessions/:sessionId" element={<SessionDetailsPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/staff/login" element={<StaffLoginPage />} />
        <Route path="/signup" element={<SignupPage />} />
        <Route path="/activate" element={<ActivateAccountPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route path="/invitations/accept" element={<InviteAcceptPage />} />

        {/* Administrator Console routes */}
        <Route
          path="/admin"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <Navigate to="/admin/dashboard" replace />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/overview"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <Navigate to="/admin/dashboard" replace />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/dashboard"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminDashboardPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/events"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminEventsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/sessions"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminSessionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/registrations"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminRegistrationsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/volunteers"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminVolunteersPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/checkins"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminCheckinsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/corrections"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminCorrectionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/users"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminUsersPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/invitations"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminInvitationsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/audit-logs"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminAuditLogsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/admin/profile"
          element={
            <RequireAuth>
              <RequireRole role="admin">
                <AdminProfilePage />
              </RequireRole>
            </RequireAuth>
          }
        />

        {/* Participant routes */}
        <Route
          path="/me/registrations"
          element={
            <RequireAuth>
              <RequireRole role="participant">
                <MyRegistrationsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/me/registrations/:registrationId/confirmation"
          element={
            <RequireAuth>
              <RequireRole role="participant">
                <RegistrationConfirmationPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/me/attendance"
          element={
            <RequireAuth>
              <RequireRole role="participant">
                <AttendanceHistoryPage />
              </RequireRole>
            </RequireAuth>
          }
        />

        {/* Volunteer routes */}
        <Route
          path="/volunteer/sessions"
          element={
            <RequireAuth>
              <RequireRole role="volunteer">
                <VolunteerSessionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/volunteer/sessions/:sessionId/checkin"
          element={
            <RequireAuth>
              <RequireRole role="volunteer">
                <VolunteerCheckinPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/volunteer/corrections"
          element={
            <RequireAuth>
              <RequireRole role="volunteer">
                <VolunteerCorrectionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />

        {/* Organizer routes */}
        <Route
          path="/organizer/overview"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerOverviewPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/events"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerEventsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/events/new"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerEventFormPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/events/:eventId/edit"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerEventFormPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/events/:eventId/sessions/new"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerSessionFormPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/sessions"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerSessionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/sessions/:sessionId/edit"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerSessionFormPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/sessions/:sessionId/capacity"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerCapacityPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/roster"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerRosterPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/sessions/:sessionId/roster"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerRosterPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/registrations/:registrationId"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerRegistrationDetailsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/volunteers"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerVolunteersPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/volunteers/assignments"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerVolunteerAssignmentsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/corrections"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerCorrectionsPage />
              </RequireRole>
            </RequireAuth>
          }
        />
        <Route
          path="/organizer/audit-logs"
          element={
            <RequireAuth>
              <RequireRole role="organizer">
                <OrganizerAuditLogsPage />
              </RequireRole>
            </RequireAuth>
          }
        />

        {/* Default fallback */}
        <Route path="/" element={<Navigate to="/events" replace />} />
        <Route path="*" element={<Navigate to="/events" replace />} />
      </Routes>
    </AuthProvider>
  );
}
