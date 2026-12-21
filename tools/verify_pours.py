"""同版覆铜复验的命令行入口，保留已有的记录核对接口。"""

from kelvinscope.revalidation import check_endpoints, main, verify_records

__all__ = ["check_endpoints", "main", "verify_records"]


if __name__ == "__main__":
    main()
