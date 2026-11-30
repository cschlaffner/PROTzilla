import json
from copy import deepcopy
from pathlib import Path
from queue import Empty, Queue
from shutil import copy2, make_archive
import traceback
from zipfile import ZipFile
import re
import logging

from plotly.io import to_json

import pandas as pd
from django.http import FileResponse, HttpResponse, JsonResponse, StreamingHttpResponse
from django.http.request import HttpRequest
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie

from backend.main import settings
from backend.protzilla.constants.envs import DEBUGMODE
from backend.protzilla.constants.data_types import Connection
from backend.protzilla.form import Form
from backend.protzilla.run import (
    Run,
    delete_run_folder,
    get_available_run_info,
    get_available_run_names,
)
from backend.protzilla.workflow import (
    delete_workflow_file,
    get_available_workflow_names,
)
from backend.protzilla.constants.paths import (
    CUSTOM_STEPS_PATH,
    EXTERNAL_DATA_PATH,
    PROJECT_PATH,
    RUNS_PATH,
    WORKFLOWS_PATH,
)
from backend.protzilla.disk_operator import YamlOperator
from backend.protzilla.utilities.utilities import format_trace, get_memory_usage
from backend.protzilla.stepfactory import StepFactory
from backend.main.views_helper import (
    get_display_name,
    get_step,
    get_displayed_steps,
    parameters_from_post,
    sanitize_name,
    _dataframe_as_datagrid_rows,
)
from backend.protzilla.all_steps import get_all_possible_steps

database_metadata_path = EXTERNAL_DATA_PATH / "internal" / "metadata" / "uniprot.json"

# Labels of outputs not sent via the output tables API
hidden_outputs = ["messages"]
run_update_listeners = {}


def _jsonable(value):
    return json.loads(json.dumps(value, default=str))


def _step_summary(step):
    summary = get_step(step)
    summary.update(
        {
            "type": step.__class__.__name__,
            "step_name": step.form["step_name"].value,
            "display_name": step.display_name,
            "form_inputs": step.form_inputs,
            "input_handles": list(step.external_input_keys),
            "output_handles": list(step.output_keys),
        }
    )
    return _jsonable(summary)


def _select_step(run, step_id):
    if step_id not in run.steps.all_steps:
        raise ValueError(f"Unknown step id '{step_id}' in run '{run.run_name}'.")
    run.step_goto(step_id)


def _notify_run_update(run_name):
    for listener in list(run_update_listeners.get(run_name, [])):
        listener.put_nowait(None)


def run_updates(request):
    run_name = request.GET.get("run_name")
    if not run_name:
        return JsonResponse(
            {"success": False, "message": "Missing run name."}, status=400
        )

    listener = Queue()
    listeners = run_update_listeners.setdefault(run_name, set())
    listeners.add(listener)

    def events():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    listener.get(timeout=15)
                    yield "data: update\n\n"
                except Empty:
                    yield ": keep-alive\n\n"
        finally:
            listeners.discard(listener)

    response = StreamingHttpResponse(events(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@ensure_csrf_cookie
def get_csrf_token(request):
    csrf_token = get_token(request)
    return JsonResponse({"csrfToken": csrf_token, "message": "CSRF cookie set."})


def healthcheck(request):
    return HttpResponse("Healthy", content_type="text/plain")


def run_information_list(request):
    run_info = get_available_run_info()
    if type(run_info) == str:
        return JsonResponse({"success": False, "message": run_info}, safe=False)
    if not run_info or len(run_info) == 0:
        return JsonResponse(
            {
                "success": False,
                "message": "An unknown error occurred when creating run table.",
            },
            safe=False,
        )
    runs, runs_favourite, all_tags = run_info
    all_available_runs = runs_favourite + runs
    available_run_info = [all_available_runs, all_tags]

    return JsonResponse({"success": True, "data": available_run_info}, safe=False)


def all_steps(request):
    steps = get_all_possible_steps(exclude_hidden=not DEBUGMODE)
    return JsonResponse(steps, safe=False)


def workflow_name_list(request):
    workflow_names = get_available_workflow_names()

    return JsonResponse(workflow_names, safe=False)


def toggle_favourite(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        run = Run(run_name)
        metadata = run.metadata_read()
        metadata["favourite"] = not metadata.get("favourite", False)
        run.update_metadata(metadata)

        return JsonResponse({"success": True, "message": "Favourited run"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def add_tag(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        run_tag = data.get("tag_name")

        run = Run(run_name)
        metadata = run.metadata_read()
        tags = metadata.get("tags", set())
        tags.add(run_tag)
        metadata["tags"] = tags
        run.update_metadata(metadata)

        return JsonResponse({"success": True, "message": "Added tag"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def delete_tag(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        run_tag = data.get("tag_name")

        run = Run(run_name)
        metadata = run.metadata_read()
        tags = metadata.get("tags", set())
        tags.remove(run_tag)
        metadata["tags"] = tags
        run.update_metadata(metadata)

        return JsonResponse({"success": True, "message": "Deleted tag"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def add_run(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        workflow_name = data.get("workflow_name")
        df_mode_name = data.get("df_mode_name")

        converted_run_name, additional_message = sanitize_name(run_name)

        try:
            run = Run(
                converted_run_name,
                workflow_name,
                df_mode_name,
            )
            # No explicit write needed: a new run is saved by Run.__init__
            # (_workflow_read is @auto_save).
            _notify_run_update(converted_run_name)
            message = (
                f"Created run {converted_run_name}. \n{additional_message}"
                if len(additional_message) > 0
                else f"Created run {converted_run_name}."
            )
            return JsonResponse(
                {
                    "success": True,
                    "message": message,
                    "data": {
                        "run_name": converted_run_name,
                        "name": converted_run_name,
                        "workflow_name": workflow_name,
                        "df_mode": run.df_mode,
                        "run_path": str(run.run_path),
                        "name_message": additional_message,
                    },
                }
            )
        except Exception as e:
            msg = "Error when creating run: " + str(e)
            return JsonResponse(
                {
                    "success": False,
                    "message": msg,
                    "traceback": format_trace(traceback.format_exception(e)),
                },
                status=404,
            )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def delete_run(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        try:
            if run_name in Run._instances:
                # there are the following three cases:
                # 1. The run is in memory and healthy: We successfully retrieve it and
                #    use its delete method to clean up state and release file locks.
                # 2. The run is in memory but corrupted: Instantiation fails,
                #    so we catch the exception, forcefully evict it from the cache,
                #    and wipe the folder directly.
                # 3. (Handled by the else block) The run is NOT in memory: We bypass
                #    instantiation entirely to save resources and directly wipe the folder.
                try:
                    run = Run(run_name)
                    run.delete_run()
                except Exception:
                    Run._instances.pop(run_name, None)
                    delete_run_folder(run_name)
            else:
                delete_run_folder(run_name)

            return JsonResponse({"success": True, "message": "Deleted run"})
        except Exception as e:
            return JsonResponse(
                {
                    "success": False,
                    "message": str(e),
                    "traceback": format_trace(traceback.format_exception(e)),
                },
                status=500,
            )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def continue_run(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        Run(run_name)

        return JsonResponse({"success": True, "message": "Continued run"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def update_run_name(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        new_run_name = data.get("new_run_name")
        converted_run_name, additional_message = sanitize_name(new_run_name)

        try:
            if converted_run_name in get_available_run_names():
                return JsonResponse(
                    {
                        "success": False,
                        "message": f"Run name {converted_run_name} already exists.",
                    }
                )

            run = Run(run_name)
            run.update_run_name(converted_run_name)

            message = (
                f"Run name updated from {run_name} to {converted_run_name}. \n{additional_message}"
                if len(additional_message) > 0
                else f"Run name updated from {run_name} to {converted_run_name}."
            )
            return JsonResponse(
                {
                    "success": True,
                    "message": message,
                    "data": {"run_name": converted_run_name},
                }
            )
        except Exception as e:
            if isinstance(e, OSError):
                return JsonResponse(
                    {"success": False, "message": "Run name already exists."}
                )
            return JsonResponse(
                {"success": False, "message": "Error when renaming run: " + str(e)},
                status=404,
            )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def export_run(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        run_directory = RUNS_PATH / run_name
        run_zip_path = settings.FILE_UPLOAD_TEMP_DIR / run_name
        run_zip_path_absolute = settings.FILE_UPLOAD_TEMP_DIR / f"{run_name}.zip"

        make_archive(run_zip_path, "zip", run_directory)

        return FileResponse(open(run_zip_path_absolute, "rb"), as_attachment=True)
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def import_run(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_file = data.get("run_file")

        run_name = run_file.removesuffix(".zip")

        run_zip = ZipFile(settings.FILE_UPLOAD_TEMP_DIR / run_file)

        run_zip.extractall(path=RUNS_PATH / run_name)

        return JsonResponse({"success": True, "message": "Imported the workflow"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


# Note: unused
def add_plot(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        parameters = parameters_from_post(request.POST)
        run = Run(run_name)
        if run.current_step.display_name == "plot":
            del parameters["chosen_method"]
            run.current_form(parameters)
            run.step_calculate()
        else:
            run.current_step.plot(parameters)

        return JsonResponse({"success": True, "message": "Created plot"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def add_step(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        method = data.get("method")

        run = Run(run_name)
        step = StepFactory.create_step(method, run.steps)
        step_name = data.get("step_name", "").strip()
        if step_name:
            step.form["step_name"].value = step_name
        run.step_add(step)  # @auto_save: already written to disk
        _notify_run_update(run_name)

        return JsonResponse(
            {
                "success": True,
                "message": "Added step: " + method,
                "data": _step_summary(step),
            },
            safe=False,
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def custom_steps(request):
    operator = YamlOperator()

    if request.method == "GET":
        templates = [
            {"name": path.stem, "step_name": operator.read(path)["step_name"]}
            for path in sorted(CUSTOM_STEPS_PATH.glob("*.yaml"))
        ]
        return JsonResponse({"success": True, "data": templates})

    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)

    def template_path(name):
        filename, _ = sanitize_name(name.strip())
        if not filename:
            raise ValueError("Please provide a name.")
        return CUSTOM_STEPS_PATH / f"{filename}.yaml"

    try:
        action = data.get("action")
        if action == "save":
            run = Run(data.get("run_name"))
            step = run.steps.get_step_by_id(data.get("step_id"))
            if step.section != "custom":
                raise ValueError("Only custom steps can be saved.")
            name = data.get("name", "").strip()
            operator.write(
                template_path(name),
                {
                    "step_name": name,
                    "inputs": step.form["selected_inputs"].value,
                    "outputs": step.form["selected_outputs"].value,
                    "code": step.form["code"].value,
                },
            )
        elif action == "add":
            template = operator.read(template_path(data.get("name", "")))
            run = Run(data.get("run_name"))
            step = StepFactory.create_step("CustomPythonStep", run.steps)
            step.form.update_values(
                {
                    "step_name": template["step_name"],
                    "selected_inputs": template["inputs"],
                    "selected_outputs": template["outputs"],
                    "code": template["code"],
                }
            )
            run.step_add(step)
        elif action == "rename":
            old_path = template_path(data.get("name", ""))
            new_name = data.get("new_name", "").strip()
            template = operator.read(old_path)
            template["step_name"] = new_name
            new_path = template_path(new_name)
            operator.write(new_path, template)
            if old_path != new_path:
                old_path.unlink()
        elif action == "delete":
            template_path(data.get("name", "")).unlink()
        else:
            raise ValueError("Unknown custom step action.")
    except Exception as error:
        return JsonResponse({"success": False, "message": str(error)}, status=400)

    return JsonResponse({"success": True, "message": "Custom step updated."})


def delete_step(request):
    """
    API call. Deletes the step with the given instance identifier
    """
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    run_name = data.get("run_name")
    step_id = data.get("step_id")

    run = Run(run_name)

    try:
        run.step_remove(step_id)  # @auto_save: already written to disk
        _notify_run_update(run_name)
    except ValueError as e:
        return JsonResponse(
            {"success": False, "message": "Cannot delete step: " + str(e)}
        )

    return JsonResponse({"success": True, "message": "Deleted step"})


def navigate_to_step(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        step_id = data.get("step_id")

        run = Run(run_name)
        run.step_goto(step_id)

        return JsonResponse({"success": True, "message": "Navigated successfully"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def set_step_pos(request) -> JsonResponse:
    if request.method == "POST":
        data = json.loads(request.body)
        run_name: str = data.get("run_name")
        step_id = data.get("step_id")
        x = data.get("x")
        y = data.get("y")

        if run_name is None or step_id is None or x is None or y is None:
            return JsonResponse(
                {"success": False, "message": "Missing parameters"}, status=400
            )

        run = Run(run_name)
        run.set_step_pos(step_id, float(x), float(y))

        return JsonResponse({"success": True, "message": "Updated step position"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def connect_steps(request) -> JsonResponse:
    if request.method == "POST":
        data = json.loads(request.body)
        run_name: str = data.get("run_name")
        connection: Connection = data.get("connection")
        run = Run(run_name)
        try:
            # connect_steps changes run.steps directly (it's not an @auto_save method),
            # so do it inside modify() to hold the run's lock and save afterwards.
            with run.modify():
                run.steps.connect_steps(connection, run)
            _notify_run_update(run_name)
            return JsonResponse(
                {
                    "success": True,
                    # we really need a general message type outside of step calculation
                    "message": {
                        "title": "Connected steps successfully",
                        # very verbose, could be condensed in the future
                        "msg": f"Step {connection['target']} now uses the output with key {connection['sourceHandle']} of step {connection['source']} as its input with key {connection['targetHandle']}.",
                    },
                }
            )
        except Exception as e:
            return JsonResponse(
                {
                    "success": False,
                    "message": dict(
                        title="Error connecting steps",
                        msg=str(e),
                        # TODO: trace is never shown atm, but should be part of a message system refactor
                        trace=format_trace(traceback.format_exception(e)),
                    ),
                }
            )

    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def disconnect_steps(request) -> JsonResponse:
    if request.method == "POST":
        data = json.loads(request.body)
        run_name: str = data.get("run_name")
        connection = data.get("connection")
        run = Run(run_name)
        try:
            # Changes run.steps directly, see connect_steps.
            with run.modify():
                run.steps.disconnect_steps(connection)
            _notify_run_update(run_name)
            return JsonResponse(
                {
                    "success": True,
                    # we really need a general message type outside of step calculation
                    "message": {
                        "title": "Disconnected steps successfully",
                        # very verbose, could be condensed in the future
                        "msg": f"Removed {connection['source']} as the input for {connection['targetHandle']} of step {connection['target']}.",
                    },
                }
            )
        except Exception as e:
            return JsonResponse(
                {
                    "success": False,
                    "message": dict(
                        title="Error disconnecting steps",
                        msg=str(e),
                        # TODO: trace is never shown atm, but should be part of a message system refactor
                        trace=format_trace(traceback.format_exception(e)),
                    ),
                }
            )

    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def get_edges(request) -> JsonResponse:
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        run = Run(run_name)
        edges = run.steps.get_edges()
        return JsonResponse({"success": True, "data": edges})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def save_workflow(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        workflow_name = data.get("workflow_name")

        run = Run(run_name)
        new_workflow_name = re.sub(r"[^\w\.-]", "-", workflow_name)
        run._workflow_save(new_workflow_name)

        return JsonResponse({"success": True, "message": "Saved workflow"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def export_workflow(request):
    if request.method == "POST":
        data = json.loads(request.body)
        workflow_name = data.get("workflow_name")

        workflow_file = WORKFLOWS_PATH / f"{workflow_name}.yaml"

        return FileResponse(open(workflow_file, "rb"), as_attachment=True)
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def import_workflow(request):
    if request.method == "POST":
        data = json.loads(request.body)
        workflow = data.get("workflow_file")
        new_name = data.get("new_name")

        workflow_file = settings.FILE_UPLOAD_TEMP_DIR / workflow

        if new_name == "":
            copy2(
                str(workflow_file),
                str((WORKFLOWS_PATH / workflow).with_suffix(".yaml")),
            )
        else:
            try:
                copy2(str(workflow_file), str(WORKFLOWS_PATH / f"{new_name}.yaml"))
            except Exception as exception:
                return JsonResponse(
                    {"success": False, "message": "That is not a valid name"},
                    status=405,
                )

        return JsonResponse({"success": True, "message": "Imported the workflow"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def delete_workflow(request):
    if request.method == "POST":
        data = json.loads(request.body)
        workflow_name = data.get("workflow_name")

        try:
            success, filename = delete_workflow_file(workflow_name)
            if not success:
                return JsonResponse(
                    {
                        "success": False,
                        "message": f"Workflow {filename} does not exist.",
                    },
                    status=404,
                )
            return JsonResponse({"success": True, "message": "Deleted run"})
        except Exception as e:
            traceback.print_exc()
            return JsonResponse(
                {
                    "success": False,
                    "message": format_trace(traceback.format_exception(e)),
                },
                status=404,
            )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def get_run_data(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        run = Run(run_name)
        run_data = {}

        if run.current_step is not None:
            run_data["displayed_steps"] = get_displayed_steps(run.steps)
            run_data["current_section"] = run.current_step.section
            run_data["current_step_id"] = run.steps.current_selected_step_id
            run_data["recommended_next_step_id"] = run.steps.recommended_next_step_id
            run_data["memory_usage"] = get_memory_usage()
            run_data["current_step_has_plot"] = (
                True if run.current_step.plot_method is not None else False
            )
            run_data["__dbg_graph_nodes"] = list(run.steps.graph.nodes())
            run_data["graph_edges"] = run.steps.get_edges()
        else:
            run_data["displayed_steps"] = []
            run_data["current_section"] = None
            run_data["current_step"] = None
            run_data["current_step_id"] = None
            run_data["memory_usage"] = get_memory_usage()
            run_data["current_step_has_plot"] = False

        return JsonResponse(
            {"success": True, "message": "Got the data for the run", "data": run_data},
            safe=False,
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def get_step_form(request):
    if request.method == "POST":
        data: dict = json.loads(request.body)
        run_name = data.get("run_name")
        new_form_values = data.get("data")

        run = Run(run_name)

        if new_form_values != {}:
            run.steps.invalidate_current_and_following_steps()

        form = run.current_form(new_form_values)

        return JsonResponse(
            {"success": True, "message": "Received input parameters", "data": form},
            safe=False,
            encoder=Form.CustomEncoder,
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def set_step_parameters(request):
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    try:
        run = Run(data.get("run_name"))
        _select_step(run, data.get("step_id"))
        if (
            data.get("custom_only")
            and run.current_step.__class__.__name__ != "CustomPythonStep"
        ):
            raise ValueError(f"Step '{data.get('step_id')}' is not a CustomPythonStep.")
        parameters = data.get("parameters", {})
        # One modify() block so marking steps outdated and setting the form are
        # locked and written together, not as two separate saves.
        with run.modify():
            run.step_set_outdated()
            run.current_form(parameters)
        _notify_run_update(data.get("run_name"))
        return JsonResponse(
            {
                "success": True,
                "data": {
                    "run_name": data.get("run_name"),
                    "step_id": data.get("step_id"),
                    "parameters": parameters,
                    "stored_form_inputs": _jsonable(run.current_step.form_inputs),
                },
            },
            encoder=Form.CustomEncoder,
        )
    except Exception as error:
        return JsonResponse({"success": False, "message": str(error)}, status=400)


def rename_step(request):
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    try:
        step_name = data.get("step_name", "").strip()
        if not step_name:
            raise ValueError("Step name must not be empty.")
        run = Run(data.get("run_name"))
        _select_step(run, data.get("step_id"))
        # Changes the step directly (no @auto_save method), so lock and save via modify().
        with run.modify():
            run.current_step.form["step_name"].value = step_name
        _notify_run_update(data.get("run_name"))
        return JsonResponse(
            {
                "success": True,
                "data": {
                    "run_name": data.get("run_name"),
                    "step": _step_summary(run.current_step),
                },
            }
        )
    except Exception as error:
        return JsonResponse({"success": False, "message": str(error)}, status=400)


def set_step_input_file(request):
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    try:
        run = Run(data.get("run_name"))
        _select_step(run, data.get("step_id"))
        input_name = data.get("input_name")
        path = Path(data.get("file_path", "")).expanduser().resolve()
        imported_path = PROJECT_PATH / "mcp-server" / "imported-data" / path.name
        if not path.is_file() and imported_path.is_file():
            path = imported_path
        if not path.is_file():
            raise ValueError(
                f"File '{data.get('file_path')}' does not exist or is not a file."
            )
        if input_name not in run.current_step.form:
            raise ValueError(
                f"Unknown input field '{input_name}' on step '{data.get('step_id')}'."
            )
        if getattr(run.current_step.form[input_name], "type", None) != "file":
            raise ValueError(
                f"Input field '{input_name}' on step '{data.get('step_id')}' is not a file field."
            )
        # Same as in set_step_parameters: one locked change, one save.
        with run.modify():
            run.step_set_outdated()
            run.current_form({input_name: str(path)})
        _notify_run_update(data.get("run_name"))
        return JsonResponse(
            {
                "success": True,
                "data": {
                    "run_name": data.get("run_name"),
                    "step_id": data.get("step_id"),
                    "input_name": input_name,
                    "file_path": str(path),
                    "stored_form_inputs": _jsonable(run.current_step.form_inputs),
                },
            },
            encoder=Form.CustomEncoder,
        )
    except Exception as error:
        return JsonResponse({"success": False, "message": str(error)}, status=400)


def get_step_plots(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")

        run = Run(run_name)
        if run.current_step is not None:
            plots = [to_json(plot) for plot in run.current_plots.plots]
        else:
            plots = []

        return JsonResponse(
            {"success": True, "message": "Got the plot(s) for the step", "data": plots},
            safe=False,
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


# Plot settings a plot may be re-rendered with for export, see rerender_plot.
RERENDER_PLOT_SETTING_KEYS = ("width", "height", "text_size", "font", "custom_font")


def rerender_plot(request: HttpRequest):
    """
    Renders the plots of the current step again with the given plot settings (without storing them in the run) and
    returns them as JSON.

    Needed for plots that lead to fixed layout, i.e. that calculate their geometry based on absolute pixels values,
    e.g., the PTM visualization plots (layout.meta.fixed_layout). They can only be resized for exporting by recreating
    the plot from scratch.
    """
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    run = Run(data.get("run_name"))
    step = run.current_step
    if step is None or not hasattr(step, "render_plots_with_settings"):
        return JsonResponse(
            {
                "success": False,
                "message": "The plots of this step cannot be re-rendered for export.",
            },
            status=400,
        )

    plot_settings = {
        key: value
        for key, value in (data.get("plot_settings") or {}).items()
        if key in RERENDER_PLOT_SETTING_KEYS and value not in (None, "")
    }
    try:
        plots = step.render_plots_with_settings(run.steps, plot_settings)
    except Exception as e:
        logging.exception("Re-rendering plot for export failed")
        return JsonResponse(
            {
                "success": False,
                "message": f"Could not render the plot at this size: {e}",
                "trace": format_trace(traceback.format_exception(e)),
            },
            status=400,
        )

    return JsonResponse(
        {"success": True, "data": [to_json(plot) for plot in plots]}, safe=False
    )


def get_png_from_step(request: HttpRequest):
    """
    API call. Returns a base64-encoded PNG of a step output to the front-end
    """
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    run_name = data.get("run_name")
    step_id = data.get("step_id")
    output_key = data.get("output_key")

    run = Run(run_name)
    step = run.steps.get_step_by_id(step_id)
    output = step.output.get(output_key)
    if not isinstance(output, bytes):
        return JsonResponse(
            {
                "success": False,
                "message": f"Requested output must be bytes object, is {str(type(output))}",
            },
            status=405,
        )

    content = output.decode("utf-8")
    return JsonResponse({"success": True, "message": "OK", "data": content})


def get_current_step_table_data(request):
    """
    API call. Returns a specific delimited and optionally filtered and/or sorted slice of data
    from a specified table of the current step's outputs.
    """
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)

    run_name = data.get("run_name")
    table_label = data.get("table_label")
    start_index = data.get("start_index")
    end_index = data.get("end_index")
    sort_field = data.get("sort_field")
    sort_direction = data.get("sort_direction", "asc")
    filters_raw = data.get("filters", "[]")
    filters = json.loads(filters_raw)

    response: dict[str, object | None] = {
        "success": False,
        "message": None,
        "rows": None,
        "total_row_count": 0,
    }

    run = Run(run_name)

    if run.current_step is None:
        response["message"] = "No step selected"
        return JsonResponse(response, status=500)

    step_output = run.current_outputs[table_label]
    if step_output is None:
        response["message"] = "Requested step output not found"
        return JsonResponse(response, status=404)

    # Serialise compatible lists
    # TODO #49 this should be refactored to be stored somewhere and not be calculated on every call (can take a few seconds)
    # Potential fix: Do not use lists?
    if (
        ("_df" not in table_label)
        and (table_label not in hidden_outputs)
        and (type(step_output) == list)
    ):
        step_output = pd.DataFrame({table_label: step_output})

    if isinstance(step_output, pd.DataFrame):
        for f in filters:
            field = f.get("field")
            operator = f.get("operator")
            value = f.get("value")

            if not field or value is None:
                continue

            col = step_output[field]
            if operator == "contains":
                step_output = step_output[
                    col.astype(str).str.contains(str(value), case=False, na=False)
                ]
            elif operator == "equals":
                step_output = step_output[
                    col.astype(str).str.lower() == str(value).lower()
                ]
            elif operator == "=":
                step_output = step_output[col == float(value)]
            elif operator == ">":
                step_output = step_output[col > float(value)]
            elif operator == "<":
                step_output = step_output[col < float(value)]

        if sort_field:
            step_output = step_output.sort_values(
                by=sort_field,
                ascending=(sort_direction == "asc"),
                na_position="last",
            )

        response["total_row_count"] = len(step_output)

        paginated_output = step_output.iloc[start_index:end_index]

        serialised_output = _dataframe_as_datagrid_rows(paginated_output)
    else:
        serialised_output = None

    if serialised_output is None:
        response["rows"] = [
            {
                "Info": f"This step output of type {str(type(step_output))} cannot be displayed as a table"
            }
        ]
    else:
        response["success"] = True
        response["rows"] = serialised_output

    return JsonResponse(response)


def get_current_step_output_labels(request):
    """
    API call. Returns all output labels of the current step and their respective visual labels
    """

    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)

    run_name = data.get("run_name")
    run = Run(run_name)

    response = {
        "success": False,
        "message": None,
        "outputs": [],
    }

    if run.current_step is None:
        response["message"] = "No step selected"
        return JsonResponse(response, status=500)

    for label, data in run.current_outputs:
        if label not in hidden_outputs:
            response["outputs"].append(
                {
                    "label": label,
                    "display_name": get_display_name(label),
                    "output_type": data.output_type,
                }
            )

    response["success"] = True
    return JsonResponse(response)


def calculate_step(request):
    if request.method == "POST":
        data = json.loads(request.body)
        run_name = data.get("run_name")
        user_input = data.get("data", {})

        run = Run(run_name)
        if data.get("step_id"):
            _select_step(run, data.get("step_id"))

        if not run.current_step_ready_for_calculation:
            return JsonResponse(
                {
                    "success": False,
                    "message": dict(
                        level=logging.ERROR,
                        msg="At least one dependent step has not been calculated yet",
                    ),
                }
            )

        # Both are @auto_save. Wrapping them in one modify() block means the run is
        # locked and written once, after the calculation, so the response (and the MCP
        # server's read of run.yaml after it) sees the calculated state.
        with run.modify():
            run.current_form(user_input)
            run.step_calculate()
        _notify_run_update(run_name)

        calculation_data = {}
        calculation_data["step_id"] = run.current_step.instance_identifier
        calculation_data["status"] = run.current_step.calculation_status
        calculation_data["messages"] = [
            message for message in run.current_messages.messages
        ]

        if calculation_data["status"] != "complete":
            return JsonResponse(
                {
                    "success": False,
                    "message": calculation_data["messages"],
                    "data": calculation_data,
                },
                status=500,
            )
        return JsonResponse(
            {
                "success": True,
                "message": calculation_data["messages"],
                "data": calculation_data,
            },
            safe=False,
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )


def calculate_run(request):
    if request.method != "POST":
        return JsonResponse(
            {"success": False, "message": "Invalid request method"}, status=405
        )

    data = json.loads(request.body)
    try:
        run = Run(data.get("run_name"))
        steps = []
        failed_step_id = None

        for step_id in run.steps.all_step_ids_toposorted:
            # step.calculate etc. change the step directly (not via @auto_save), so the
            # whole per-step change runs inside modify(): it holds the run's lock and
            # writes the run once after each step, as before.
            with run.modify():
                run.step_goto(step_id)
                step = run.current_step
                values = {
                    field.name: deepcopy(field.value)
                    for field in step.form.input_fields
                    if hasattr(field, "name")
                    and hasattr(field, "value")
                    and field.value not in (None, "", [])
                }
                step.modify_form(run)
                step.form.update_values(values)
                step.calculate(run.steps)
            _notify_run_update(data.get("run_name"))

            steps.append(
                {
                    "step_id": step_id,
                    "type": step.__class__.__name__,
                    "status": step.calculation_status,
                    "messages": list(step.messages.messages),
                }
            )
            if step.calculation_status != "complete":
                failed_step_id = step_id
                break

        return JsonResponse(
            {
                "success": True,
                "data": {
                    "run_name": data.get("run_name"),
                    "status": "complete" if failed_step_id is None else "failed",
                    "completed_step_count": sum(
                        step["status"] == "complete" for step in steps
                    ),
                    "failed_step_id": failed_step_id,
                    "steps": steps,
                },
            }
        )
    except Exception as error:
        return JsonResponse({"success": False, "message": str(error)}, status=400)


def upload_file(request):
    if request.method == "POST" and request.FILES.get("file"):
        return JsonResponse({"success": True, "message": "File uploaded successfully!"})
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request method or no file provided"},
            status=400,
        )
