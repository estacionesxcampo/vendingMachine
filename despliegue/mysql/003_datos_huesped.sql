-- Datos completos del huésped al registrarse (pedido 3/12): apellido, documento, nacionalidad, dirección y país.
ALTER TABLE usuarios
  ADD COLUMN apellido     VARCHAR(120) NOT NULL DEFAULT '' AFTER nombre,
  ADD COLUMN documento    VARCHAR(30)  NOT NULL DEFAULT '' AFTER apellido,
  ADD COLUMN nacionalidad VARCHAR(60)  NOT NULL DEFAULT '' AFTER documento,
  ADD COLUMN direccion    VARCHAR(200) NOT NULL DEFAULT '' AFTER nacionalidad,
  ADD COLUMN pais         VARCHAR(60)  NOT NULL DEFAULT '' AFTER direccion;
