import { Alert, Button } from 'antd';

export interface SecurityBootstrapErrorProps {
  onRetry: () => void;
}

export function SecurityBootstrapError({
  onRetry,
}: SecurityBootstrapErrorProps) {
  return (
    <main className="security-bootstrap-error">
      <Alert
        type="error"
        showIcon
        message="本地服务连接失败"
        description="请确认启动器仍在运行，然后重试。"
        action={
          <Button
            type="primary"
            aria-label="重试"
            onClick={onRetry}
          >
            重试
          </Button>
        }
      />
    </main>
  );
}
