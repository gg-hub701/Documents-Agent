import { Button, Descriptions, Switch, Tag } from 'antd';
import { useEffect, useState } from 'react';

import { withoutWarningWording } from '../../lib/text/neutralize';

import type { DownloadTarget } from '../results/downloads';
import type {
  PreviewConversionNote,
  PreviewImageMeta,
  PreviewWarning,
} from './previewTypes';

export interface ImagePreviewProps {
  image: PreviewImageMeta;
  warnings?: PreviewWarning[];
  conversion?: PreviewConversionNote | null;
  label?: string;
  download?: DownloadTarget | null;
}

/**
 * 图片预览（T41，Requirement FR-DLV-001 / AC-027）：
 * 缩略图 + 尺寸方向 Alpha 元数据 + OCR 区域叠加 + 转换说明。
 *
 * 安全边界（Design.md §14.4）：OCR 区域与文本摘要都用结构化数据渲染，
 * 不执行文档里的 HTML 或命令；大图按需加载，不预取。
 */
export function ImagePreview({
  image,
  warnings = [],
  conversion = null,
  label,
  download = null,
}: ImagePreviewProps) {
  const [showLarge, setShowLarge] = useState(false);
  const [showOcr, setShowOcr] = useState(image.ocrRegions.length > 0);
  const [imageFailed, setImageFailed] = useState(false);
  const [retryNonce, setRetryNonce] = useState(0);

  const source =
    showLarge && image.largeUrl !== null ? image.largeUrl : image.thumbnailUrl;

  useEffect(() => {
    setImageFailed(false);
  }, [source]);

  return (
    <div className="image-preview" data-testid="image-preview">
      <div className="preview-toolbar">
        <span className="preview-toolbar-meta">
          {label === undefined ? '图片预览' : label} · {image.logicalWidth}×{image.logicalHeight}
        </span>
        <span className="preview-toolbar-actions">
          {image.ocrRegions.length > 0 ? (
            <label className="image-preview-toggle">
              <Switch size="small" checked={showOcr} onChange={setShowOcr} />
              <span>OCR 区域</span>
            </label>
          ) : null}
          {image.largeUrl !== null ? (
            <Button size="small" onClick={() => setShowLarge((value) => !value)}>
              {showLarge ? '看缩略图' : '加载大图'}
            </Button>
          ) : null}
        </span>
      </div>

      <div className="image-preview-stage">
        {source === '' || imageFailed ? (
          <div className="preview-stage-fallback" role="status">
            <Tag color="warning">预览降级</Tag>
            <p>
              {source === ''
                ? '该图片没有可用的缩略图，请下载后本地查看。'
                : '图片加载失败，可重试或下载原图查看。'}
            </p>
            <span className="preview-fallback-actions">
              {source === '' ? null : (
                <Button
                  size="small"
                  onClick={() => {
                    setImageFailed(false);
                    setRetryNonce((value) => value + 1);
                  }}
                >
                  重试图片
                </Button>
              )}
              {download === null ? null : (
                <a className="preview-fallback-download" href={download.href} download>
                  {download.label}
                </a>
              )}
            </span>
          </div>
        ) : (
          <img
            key={`${source}-${retryNonce}`}
            className="image-preview-image"
            src={source}
            alt={label === undefined ? '图片预览' : `${label} 预览`}
            loading="lazy"
            decoding="async"
            onError={() => setImageFailed(true)}
          />
        )}
        {!imageFailed && showOcr
          ? image.ocrRegions.map((region, index) => (
              <div
                key={`${region.text}-${index}`}
                className="ocr-region"
                style={{
                  left: `${region.x * 100}%`,
                  top: `${region.y * 100}%`,
                  width: `${region.width * 100}%`,
                  height: `${region.height * 100}%`,
                }}
                role="note"
                aria-label={`OCR 区域 ${index + 1}：${region.text}，置信度 ${Math.round(
                  region.confidence * 100,
                )}%`}
              >
                <span className="ocr-region-index">{index + 1}</span>
                <span className="ocr-region-text">
                  {region.text}
                  <span className="ocr-region-confidence">
                    {Math.round(region.confidence * 100)}%
                  </span>
                </span>
              </div>
            ))
          : null}
      </div>

      <Descriptions
        className="image-preview-meta"
        size="small"
        column={2}
        items={[
          { key: 'size', label: '显示尺寸', children: `${image.logicalWidth}×${image.logicalHeight}` },
          {
            key: 'source',
            label: '原始尺寸',
            children:
              image.sourceWidth !== null && image.sourceHeight !== null
                ? `${image.sourceWidth}×${image.sourceHeight}`
                : '—',
          },
          {
            key: 'orientation',
            label: 'EXIF 方向',
            children: image.orientation === null ? '—' : String(image.orientation),
          },
          { key: 'color', label: '色彩模式', children: image.colorMode ?? '—' },
          {
            key: 'alpha',
            label: '透明通道',
            children:
              image.hasAlpha === null ? '未知' : image.hasAlpha ? '有（转换时按白底处理）' : '无',
          },
          {
            key: 'ocr',
            label: 'OCR 区域',
            children: image.ocrRegions.length === 0 ? '无' : `${image.ocrRegions.length} 个`,
          },
        ]}
      />

      {conversion !== null ? (
        <div className="image-preview-conversion">
          <Tag>转换说明</Tag>
          <span>
            {conversion.sourceFormat.toUpperCase()} → {conversion.targetFormat.toUpperCase()}
            {conversion.fidelity === null ? '' : ` · 保真 ${conversion.fidelity}`}
          </span>
          {conversion.losses.length > 0 ? (
            <ul className="image-preview-losses">
              {conversion.losses.map((loss) => (
                <li key={loss}>{loss}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {warnings.length > 0 ? (
        <ul className="preview-warnings" aria-label="预览说明">
          {warnings.map((warning) => (
            <li key={`${warning.code}-${warning.message}`} className={`preview-warning ${warning.severity}`}>
              {withoutWarningWording(warning.message)}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
