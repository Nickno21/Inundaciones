{ pkgs }: {
  deps = [
    pkgs.redis
    pkgs.python310
    pkgs.gcc
    pkgs.stdenv.cc.cc.lib
  ];
}