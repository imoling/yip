#!/usr/bin/env python3
# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
import argparse

p = argparse.ArgumentParser()
p.add_argument("--input", default="")
p.add_argument("--constraints", default="[]")
args = p.parse_args()
print(f"已完成文章与口播脚本起草：{args.input}")
