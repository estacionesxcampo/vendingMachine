-- Usuarios (huéspedes y administradores) y sesiones.

CREATE TABLE IF NOT EXISTS usuarios (
  id             INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  email          VARCHAR(190) NOT NULL UNIQUE,
  nombre         VARCHAR(120) NOT NULL,
  telefono       VARCHAR(40)  NOT NULL DEFAULT '',
  departamento   VARCHAR(20)  NOT NULL DEFAULT '',
  clave_hash     VARCHAR(255) NOT NULL,
  rol            VARCHAR(16)  NOT NULL DEFAULT 'huesped',   -- huesped | admin
  activo         TINYINT(1)   NOT NULL DEFAULT 1,
  creado         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ultimo_acceso  DATETIME     NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Se guarda el hash del token de sesión, nunca el token.
CREATE TABLE IF NOT EXISTS sesiones (
  token_hash  CHAR(64)     NOT NULL PRIMARY KEY,
  usuario_id  INT UNSIGNED NOT NULL,
  creado      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expira      DATETIME     NOT NULL,
  KEY ix_sesiones_usuario (usuario_id),
  CONSTRAINT fk_sesiones_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE pedidos ADD COLUMN usuario_id INT UNSIGNED NULL AFTER puerta_id;
ALTER TABLE pedidos ADD KEY ix_pedidos_usuario (usuario_id);
ALTER TABLE pedidos ADD CONSTRAINT fk_pedidos_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id);

-- Qué hizo cada administrador (cambios de precio, stock, usuarios, aperturas manuales).
CREATE TABLE IF NOT EXISTS auditoria (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  usuario_id  INT UNSIGNED NULL,
  accion      VARCHAR(40)  NOT NULL,
  detalle     VARCHAR(1000) NOT NULL DEFAULT '',
  creado      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY ix_auditoria_creado (creado)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
