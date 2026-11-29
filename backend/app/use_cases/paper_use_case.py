from typing import Generic, Protocol, TypeVar

Request = TypeVar("Request")
Response = TypeVar("Response")
Input = TypeVar("Input", contravariant=True)
Output = TypeVar("Output", covariant=True)
Presented = TypeVar("Presented", contravariant=True)


class InputBoundary(Protocol[Input, Output]):
    def execute(self, request: Input) -> Output: ...


class OutputBoundary(Protocol[Presented]):
    def present(self, output: Presented) -> None: ...


class PaperUseCase(Generic[Request, Response]):
    presenter: OutputBoundary[Response] | None

    def execute(self, request: Request) -> Response:
        output = self.handle(request)
        if self.presenter is not None:
            self.presenter.present(output)
        return output

    def handle(self, request: Request) -> Response:
        raise NotImplementedError
