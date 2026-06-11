{ pkgs }: {
  deps = [
    pkgs.python310
    pkgs.python310Packages.pip
    pkgs.stdenv.cc.cc
    pkgs.zlib
    pkgs.redis  # <-- Agrega esta línea
  ];
}