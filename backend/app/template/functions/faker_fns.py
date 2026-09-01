"""中文 Faker 函数封装。

对外提供一个命名空间对象 `faker`，让模板里写 `${faker.name()}` 这样调用。

SandboxedEnvironment 会拒绝访问 _ 开头的属性，但允许调用方法名是普通名字的方法，
所以这里把 Faker 实例的常用方法重打包到一个普通 dict-like 对象上。
"""

from __future__ import annotations

from faker import Faker

# 单例 Faker(中文)：所有调用共享生成器，速度快、确定性靠业务自己 seed
_FAKER = Faker("zh_CN")


class _FakerNamespace:
    """暴露给模板的"白名单" Faker 接口。

    不直接暴露 Faker 实例，避免用户访问到不安全方法/属性。
    """

    def name(self) -> str:
        return _FAKER.name()

    def first_name(self) -> str:
        return _FAKER.first_name()

    def last_name(self) -> str:
        return _FAKER.last_name()

    def phone(self) -> str:
        return _FAKER.phone_number()

    def phone_number(self) -> str:
        """faker 标准属性名别名（等价 phone()）：DS 等模型按 faker 原生
        习惯写 phone_number，平台提供 phone——补别名消除这一层命名差
        （2026-08-31 基准 adversarial-05 实测）。"""
        return self.phone()

    def email(self) -> str:
        return _FAKER.email()

    def address(self) -> str:
        return _FAKER.address()

    def city(self) -> str:
        return _FAKER.city()

    def province(self) -> str:
        return _FAKER.province()

    def company(self) -> str:
        return _FAKER.company()

    def id_card(self) -> str:
        return _FAKER.ssn()

    def bank_card(self) -> str:
        # Faker zh_CN 没有 bank_card；用 credit_card_number 替代
        return _FAKER.credit_card_number()

    def ipv4(self) -> str:
        return _FAKER.ipv4()

    def ipv6(self) -> str:
        return _FAKER.ipv6()

    def user_agent(self) -> str:
        return _FAKER.user_agent()

    def text(self, max_length: int = 100) -> str:
        return _FAKER.text(max_nb_chars=max_length)

    def sentence(self) -> str:
        return _FAKER.sentence()

    def paragraph(self) -> str:
        return _FAKER.paragraph()


def faker_namespace() -> _FakerNamespace:
    """build_function_namespace 的入口：返回单例 namespace 对象。"""
    return _FAKER_NS


_FAKER_NS = _FakerNamespace()
