export class SecuritySessionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SecuritySessionError';
  }
}

export async function initializeSecuritySession(
  fetcher: typeof fetch = fetch,
): Promise<void> {
  let response: Response;
  try {
    response = await fetcher('/health', {
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch {
    throw new SecuritySessionError('本地健康检查请求失败');
  }
  if (!response.ok) {
    throw new SecuritySessionError(
      `本地服务健康检查失败 (${response.status})`,
    );
  }
  const body = (await response.json()) as { status?: string };
  if (body.status !== 'ok') {
    throw new SecuritySessionError('本地服务未处于可用状态');
  }
}
