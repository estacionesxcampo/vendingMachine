-- Expendedora: esquema inicial. Base propia `vending` (no comparte nada con otras bases del servidor).
-- Montos en guaraníes, enteros. Fechas en UTC.

CREATE TABLE IF NOT EXISTS puertas (
  id           VARCHAR(32)  NOT NULL PRIMARY KEY,         -- "visicooler", "armario"
  nombre       VARCHAR(100) NOT NULL,
  shelly       VARCHAR(64)  NOT NULL,                     -- prefijo MQTT del Shelly
  camara       VARCHAR(64)  NOT NULL,
  activa       TINYINT(1)   NOT NULL DEFAULT 1,
  actualizado  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS productos (
  id           INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  sku          VARCHAR(40)  NOT NULL UNIQUE,              -- código interno o de barras
  nombre       VARCHAR(120) NOT NULL,
  categoria    VARCHAR(40)  NOT NULL DEFAULT 'bebida',    -- bebida | snack | otro
  precio_gs    INT UNSIGNED NOT NULL,
  imagen       VARCHAR(255) NULL,
  activo       TINYINT(1)   NOT NULL DEFAULT 1,
  creado       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Qué producto hay en qué puerta y cuántos quedan.
CREATE TABLE IF NOT EXISTS stock (
  puerta_id    VARCHAR(32)  NOT NULL,
  producto_id  INT UNSIGNED NOT NULL,
  cantidad     INT          NOT NULL DEFAULT 0,
  minimo       INT          NOT NULL DEFAULT 2,           -- avisar reposición por debajo de esto
  actualizado  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (puerta_id, producto_id),
  CONSTRAINT fk_stock_puerta   FOREIGN KEY (puerta_id)   REFERENCES puertas(id),
  CONSTRAINT fk_stock_producto FOREIGN KEY (producto_id) REFERENCES productos(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pedidos (
  id               VARCHAR(32)  NOT NULL PRIMARY KEY,     -- 20261203-171954-00d2
  puerta_id        VARCHAR(32)  NOT NULL,
  estado           VARCHAR(32)  NOT NULL,
  terminado        TINYINT(1)   NOT NULL DEFAULT 0,
  monto_gs         INT UNSIGNED NOT NULL,
  pago_ref         VARCHAR(64)  NULL,
  foto_antes       VARCHAR(255) NULL,                     -- ruta relativa a datos/fotos (luego S3)
  foto_despues     VARCHAR(255) NULL,
  alerta           VARCHAR(255) NULL,
  verif_estado     VARCHAR(16)  NULL,                     -- ok | revisar | sin_foto
  verif_detalle    TEXT         NULL,
  verif_confianza  DECIMAL(4,3) NULL,
  verif_detectado  JSON         NULL,
  creado           DATETIME(3)  NOT NULL,
  actualizado      DATETIME(3)  NOT NULL,
  KEY ix_pedidos_creado (creado),
  KEY ix_pedidos_estado (estado),
  CONSTRAINT fk_pedidos_puerta FOREIGN KEY (puerta_id) REFERENCES puertas(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pedido_items (
  id              INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  pedido_id       VARCHAR(32)  NOT NULL,
  producto_id     INT UNSIGNED NULL,
  nombre          VARCHAR(120) NOT NULL,                  -- copia del nombre al momento de la venta
  cantidad        INT UNSIGNED NOT NULL,
  precio_unit_gs  INT UNSIGNED NOT NULL,                  -- copia del precio al momento de la venta
  KEY ix_items_pedido (pedido_id),
  CONSTRAINT fk_items_pedido   FOREIGN KEY (pedido_id)   REFERENCES pedidos(id),
  CONSTRAINT fk_items_producto FOREIGN KEY (producto_id) REFERENCES productos(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Cada paso del flujo (pagado, liberada, abierta, cerrada, ...), para auditar.
CREATE TABLE IF NOT EXISTS pedido_eventos (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  pedido_id  VARCHAR(32)  NOT NULL,
  orden      SMALLINT     NOT NULL,
  t          DATETIME(3)  NOT NULL,
  estado     VARCHAR(32)  NOT NULL,
  detalle    VARCHAR(500) NOT NULL DEFAULT '',
  UNIQUE KEY ux_eventos_orden (pedido_id, orden),
  CONSTRAINT fk_eventos_pedido FOREIGN KEY (pedido_id) REFERENCES pedidos(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Cobros, anulaciones y (más adelante) las respuestas de Bancard.
CREATE TABLE IF NOT EXISTS pagos (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  pedido_id   VARCHAR(32)  NOT NULL,
  pasarela    VARCHAR(20)  NOT NULL,                      -- simulado | bancard
  tipo        VARCHAR(16)  NOT NULL,                      -- cobro | anulacion
  aprobado    TINYINT(1)   NOT NULL,
  referencia  VARCHAR(64)  NULL,
  monto_gs    INT UNSIGNED NOT NULL,
  detalle     VARCHAR(500) NOT NULL DEFAULT '',
  creado      DATETIME(3)  NOT NULL,
  KEY ix_pagos_pedido (pedido_id),
  CONSTRAINT fk_pagos_pedido FOREIGN KEY (pedido_id) REFERENCES pedidos(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Todo cambio de stock queda anotado: venta, devolución por anulación, reposición, ajuste.
CREATE TABLE IF NOT EXISTS movimientos_stock (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  puerta_id    VARCHAR(32)  NOT NULL,
  producto_id  INT UNSIGNED NOT NULL,
  cantidad     INT          NOT NULL,                     -- negativo = sale, positivo = entra
  motivo       VARCHAR(16)  NOT NULL,                     -- venta | anulacion | reposicion | ajuste
  pedido_id    VARCHAR(32)  NULL,
  nota         VARCHAR(255) NOT NULL DEFAULT '',
  creado       DATETIME(3)  NOT NULL,
  KEY ix_mov_puerta_prod (puerta_id, producto_id),
  CONSTRAINT fk_mov_puerta   FOREIGN KEY (puerta_id)   REFERENCES puertas(id),
  CONSTRAINT fk_mov_producto FOREIGN KEY (producto_id) REFERENCES productos(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
