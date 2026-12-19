import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { apiRequest, ensureCsrfToken, setCsrfTokenCache, setUnauthorizedHandler } from '../api/client';
import type { Role, SignupResponse, UserProfile } from '../api/types';

interface AuthContextValue {
  user: UserProfile | null;
  loading: boolean;
  refreshMe: () => Promise<UserProfile | null>;
  login: (email: string, password: string, requestedRole?: Role) => Promise<UserProfile>;
  signup: (payload: {
    email: string;
    password: string;
    full_name: string;
    invitation_token?: string;
  }) => Promise<SignupResponse>;
  logout: () => Promise<void>;
  switchRole: (role: Role) => Promise<UserProfile>;
  setAuthenticatedUser: (profile: UserProfile) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function roleHomePath(role: Role | null | undefined): string {
  if (role === 'admin') return '/admin/dashboard';
  if (role === 'organizer') return '/organizer/overview';
  if (role === 'volunteer') return '/volunteer/sessions';
  return '/me/registrations';
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const refreshMe = useCallback(async (): Promise<UserProfile | null> => {
    try {
      const profile = await apiRequest<UserProfile>('/auth/me', { skipAuthRedirect: true });
      if (profile.csrf_token) {
        setCsrfTokenCache(profile.csrf_token);
      }
      setUser(profile);
      return profile;
    } catch {
      setUser(null);
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setUser(null);
    });
    void (async () => {
      try {
        await ensureCsrfToken(false);
      } catch {
        // CSRF can be fetched lazily on mutation if initial probe fails
      }
      await refreshMe();
    })();
    return () => setUnauthorizedHandler(null);
  }, [refreshMe]);

  const login = useCallback(
    async (email: string, password: string, requestedRole?: Role): Promise<UserProfile> => {
      const profile = await apiRequest<UserProfile>('/auth/login', {
        method: 'POST',
        body: {
          email,
          password,
          ...(requestedRole ? { requested_role: requestedRole } : {}),
        },
        skipAuthRedirect: true,
      });
      if (profile.csrf_token) {
        setCsrfTokenCache(profile.csrf_token);
      }
      setUser(profile);
      return profile;
    },
    [],
  );

  const signup = useCallback(
    async (payload: {
      email: string;
      password: string;
      full_name: string;
      invitation_token?: string;
    }): Promise<SignupResponse> => {
      return apiRequest<SignupResponse>('/auth/signup', {
        method: 'POST',
        body: payload,
        skipAuthRedirect: true,
      });
    },
    [],
  );

  const logout = useCallback(async () => {
    try {
      await apiRequest('/auth/logout', { method: 'POST', skipAuthRedirect: true });
    } finally {
      setUser(null);
      setCsrfTokenCache(null);
    }
  }, []);

  const switchRole = useCallback(async (role: Role): Promise<UserProfile> => {
    const profile = await apiRequest<UserProfile>('/auth/switch-role', {
      method: 'POST',
      body: { role },
    });
    setUser(profile);
    return profile;
  }, []);

  const setAuthenticatedUser = useCallback((profile: UserProfile) => {
    if (profile.csrf_token) {
      setCsrfTokenCache(profile.csrf_token);
    }
    setUser(profile);
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        refreshMe,
        login,
        signup,
        logout,
        switchRole,
        setAuthenticatedUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
