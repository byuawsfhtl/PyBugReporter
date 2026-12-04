import asyncio
import inspect
import sys
import traceback
import threading
from functools import wraps
from PyBugReporter.src.DiscordBot import DiscordBot

import aiohttp

BUG_LABEL_NAME: str = "bug"
AUTO_LABEL_NAME: str = "auto generated"
BUG_LABEL_COLOR: str = "d73a4a"
AUTO_LABEL_COLOR: str = "ededed"

GITHUB_GRAPHQL_URL: str = "https://api.github.com/graphql"
REQUEST_TIMEOUT_SECONDS: int = 30
MAX_ATTEMPTS: int = 3
RETRY_BACKOFF_SECONDS: int = 2

class NotCreatedError(Exception):
    """Raised when someone tries to report a bug to a repo that has not been set up as a reporting destination through setVars.
    """
    pass

class GithubApiError(Exception):
    """Raised when the GitHub GraphQL API returns errors in its response.
    """
    pass

class BugHandler:
    """A class for catching exceptions and automatically creating issues on a GitHub repo.

    Attributes:
        githubKey (str): the key used to make bug reports to our github
        repoName (str): the name of the repository
        orgName (str): the name of the organization
        test (bool): whether to run in testing mode
        extraInfo (bool): whether to include extra information in the bug report
        kwargs: extra info for the bug report
    """
    githubKey: str = ''
    repoName: str = ''
    orgName: str = ''
    test: bool = False
    useDiscord: bool = False
    botToken: str = ''
    channelId: str | int = ''

    def __init__(self, githubKey: str, repoName: str, orgName: str, test: bool, useDiscord: bool = False, botToken: str = "", channelId: str | int = "") -> None:
        """Saves the given information in the BugHandler object.

        Args:
            githubKey (str): the key to use to make the issue
            repoName (str): the name of the repo to report to
            orgName (str): the organization of the repo
            test (bool): whether or not bugs in this code should actually be reported
            useDiscord (bool): whether to send the bug report to Discord
            botToken (str): the token for the Discord bot
            channelId (str | int): the ID of the Discord channel to send messages to
        """
        self.githubKey = githubKey
        self.repoName = repoName
        self.orgName = orgName
        self.test = test
        self.useDiscord = useDiscord

        if useDiscord:
            self.botToken = botToken
            self.channelId = channelId

class BugReporter:
    """Sends errors to their corresponding repos.

    Reporting never raises: if GitHub or Discord can't be reached, the failure is printed and the caller continues,
    so a failed report can't hide the original error.

    Attributes:
        handlers (dict): the created BugHandlers to use to send reports
        extraInfo (bool): whether or not extra information is being passed in
        repoName (str): the most recent set up repo to send to
    """
    handlers: dict = {}
    extraInfo: bool = False
    repoName: str

    def __init__(self, repoName: str, extraInfo: bool, **kwargs) -> None:
        """Initializes the BugReporter class as a decorator.

        Args:
            extraInfo (bool): whether to include extra information in the bug report
            **kwargs: extra info for the bug report
        """
        self.repoName = repoName
        self.extraInfo = extraInfo
        self.kwargs = kwargs

    @classmethod
    def setVars(cls, githubKey: str, repoName: str, orgName: str, test: bool, useDiscord: bool = False, botToken: str = "", channelId: str = "") -> None:
        """Sets the necessary variables to make bug reports.

        Args:
            githubKey (str): the key used to make bug reports to our github
            repoName (str): the name of the repository
            orgName (str): the name of the organization
            test (bool): whether to run in testing mode
        """
        cls.handlers[repoName] = BugHandler(githubKey, repoName, orgName, test, useDiscord, botToken, channelId)

    def __call__(self, func: callable) -> None:
        """Decorator that catches exceptions and sends a bug report to the github repository.

        Args:
            func (callable): the function to be decorated
        """
        if inspect.iscoroutinefunction(func):
            @wraps(func)
            async def wrapper_async(*args, **kwargs) -> None:
                """Wrapper function that catches exceptions and sends a bug report to the github repository.
                Works for async functions.

                Args:
                    *args: the arguments for the function
                    **kwargs: the keyword arguments for the function
                """
                repoName = self.repoName
                try:
                    return await func(*args, **kwargs)
                except Exception as e:
                    await self._handleError_async(e, repoName, args, kwargs)
            return wrapper_async
        else:
            @wraps(func)
            def wrapper(*args, **kwargs) -> None:
                """Wrapper function that catches exceptions and sends a bug report to the github repository.
                Works for synchronous functions.

                Args:
                    *args: the arguments for the function
                    **kwargs: the keyword arguments for the function
                """
                repoName = self.repoName
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    self._handleError(e, repoName, args, kwargs)
            return wrapper

    def _handleError(self, e: Exception, repoName: str, args: tuple, kwargs: dict) -> None:
        """Handles error by creating a bug report.

        Args:
            e (Exception): the exception that was raised
            repoName (str): the name of the repo to report to
            args (tuple): the arguments the decorated function was called with
            kwargs (dict): the keyword arguments the decorated function was called with

        Raises:
            e: the exception that was raised
        """
        title, description, shortDescription = self._prepare_bug_report(e, repoName, args, kwargs)

        # Check if we need to send a bug report
        if not self.handlers[repoName].test:
            self._sendBugReport(repoName, title, description, shortDescription)

        print(title)
        print(description)
        raise e

    async def _handleError_async(self, e: Exception, repoName: str, args: tuple, kwargs: dict) -> None:
        """Handles error by creating a bug report asynchronously.

        Args:
            e (Exception): the exception that was raised
            repoName (str): the name of the repo to report to
            args (tuple): the arguments the decorated function was called with
            kwargs (dict): the keyword arguments the decorated function was called with

        Raises:
            e: the exception that was raised
        """
        title, description, shortDescription = self._prepare_bug_report(e, repoName, args, kwargs)

        # Check if we need to send a bug report
        if not self.handlers[repoName].test:
            await self._sendBugReport_async(repoName, title, description, shortDescription)

        print(title)
        print(description)
        raise e


    def _prepare_bug_report(self, e: Exception, repoName: str, args: tuple, kwargs: dict) -> tuple[str,str,str]:
        """Prepares all information needed to send the bug report.

        Args:
            e (Exception): the exception that was raised
            repoName (str): the name of the repo to report to
            args (tuple): the arguments the decorated function was called with
            kwargs (dict): the keyword arguments the decorated function was called with

        Returns:
            tuple[str,str,str]: The title, description, and short description of the error for the report.

        """
        excType = type(e).__name__
        tb = traceback.extract_tb(sys.exc_info()[2])
        functionName = tb[-1][2]

        # title for bug report
        title = f"{repoName} had a {excType} error with the {functionName} function"

        # description for bug report
        description = f'Type: {excType}\nError text: {e}\nFunction Name: {functionName}\n\n{traceback.format_exc()}'
        description += f"\nArguments: {args}\nKeyword Arguments: {kwargs}"
        if self.extraInfo:
            description += f"\nExtra Info: {self.kwargs}"

        # shortened description for discord if too long (shortens the error text)
        start = f"# {title}\n\nType: {excType}\nError text: "
        compress = f"{e}\nTraceback: {traceback.format_exc()}"
        end = f"\n\nFunction Name: {functionName}\nArguments: {args}\nKeyword Arguments: {kwargs}"
        if self.extraInfo:
            end += f"\nExtra Info: {self.kwargs}"

        staticLength = len(start) + len(end)
        if staticLength > 2000:
            shortDescription = f"# {title}\n\n" + description[:2000 - len(f"# {title}\n\n") - 3] + "..."
        else:
            shortDescription = f"{start}{compress[:2000 - staticLength]}{end}"

        print(f"SHORT DESCRIPTION with length {len(shortDescription)}:\n{shortDescription}")
        return title,description,shortDescription

    def _sendBugReport(self, repoName: str, errorTitle: str, errorMessage: str, shortErrorMessage: str) -> None:
        """Sends a bug report to the Github repository. Never raises.

        Args:
            errorTitle (str): the title of the error
            errorMessage (str): the error message
        """
        try:
            threading.Thread(target=asyncio.run, args=(self._sendBugReport_async(repoName, errorTitle, errorMessage, shortErrorMessage),)).start()
        except Exception:
            print(f'\nFailed to send bug report "{errorTitle}":', file=sys.stderr)
            traceback.print_exc()

    async def _sendBugReport_async(self, repoName: str, errorTitle: str, errorMessage: str, shortErrorMessage: str) -> None:
        """Sends a bug report to the Github repository asynchronously. Never raises.

        Args:
            errorTitle (str): the title of the error
            errorMessage (str): the error message
        """
        await self._safeSubmitReport_async(self.handlers[repoName], errorTitle, errorMessage, shortErrorMessage, addToProject=True)

    @classmethod
    def manualBugReport(cls, repoName: str, errorTitle: str, errorMessage: str) -> None:
        """Manually sends a bug report to the Github repository.

        Args:
            repoName (str): the name of the repo to report to
            errorTitle (str): the title of the error
            errorMessage (str): the error message
        """
        asyncio.run(cls.manualBugReportAsync(repoName,errorTitle,errorMessage))

    @classmethod
    async def manualBugReportAsync(cls, repoName: str, errorTitle: str, errorMessage: str) -> None:
        """Manually sends a bug report to the Github repository.

        Only raises if the repo was never set up; failures talking to GitHub or Discord are printed instead.

        Args:
            repoName (str): the name of the repo to report to
            errorTitle (str): the title of the error
            errorMessage (str): the error message
        """
        if repoName not in cls.handlers:
            raise NotCreatedError(f"{repoName} has not been associated with a reporter")
        handler = cls.handlers[repoName]
        if handler.test == True:
            print('This is a test run and no bug report will be sent.')
            return

        discordMessage = f"## {repoName}: {errorTitle}\n{errorMessage}"
        await cls._safeSubmitReport_async(handler, errorTitle, errorMessage, discordMessage, addToProject=False)

    @classmethod
    async def _safeSubmitReport_async(cls, handler: BugHandler, errorTitle: str, errorMessage: str, discordMessage: str, addToProject: bool) -> None:
        """Submits a bug report, printing any failure instead of raising it.

        Args:
            handler (BugHandler): the object of reporting details
            errorTitle (str): the title of the error
            errorMessage (str): the error message
            discordMessage (str): the message to send to Discord
            addToProject (bool): whether to add the new issue to the Tree Growth project
        """
        try:
            await cls._submitReport_async(handler, errorTitle, errorMessage, discordMessage, addToProject)
        except Exception:
            print(f'\nFailed to send bug report "{errorTitle}" to {handler.orgName}/{handler.repoName}:', file=sys.stderr)
            traceback.print_exc()

    @classmethod
    async def _submitReport_async(cls, handler: BugHandler, errorTitle: str, errorMessage: str, discordMessage: str, addToProject: bool) -> None:
        """Creates the issue (unless it already exists) and sends the Discord message.

        Args:
            handler (BugHandler): the object of reporting details
            errorTitle (str): the title of the error
            errorMessage (str): the error message
            discordMessage (str): the message to send to Discord
            addToProject (bool): whether to add the new issue to the Tree Growth project
        """
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            # query variables
            repoId = await cls._getRepoId_async(session, handler)
            bugLabel = await cls._get_or_create_label_id_async(session, handler, repoId, BUG_LABEL_NAME, BUG_LABEL_COLOR)
            autoLabel = await cls._get_or_create_label_id_async(session, handler, repoId, AUTO_LABEL_NAME, AUTO_LABEL_COLOR)

            issueExists = await cls._checkIfIssueExists_async(session, handler, errorTitle)

            # Send to Discord if applicable
            if handler.useDiscord:
                discordBot = DiscordBot(handler.botToken, handler.channelId)
                await discordBot.send_message(discordMessage, issueExists, errorTitle)

            if issueExists:
                print('\nOur team is already aware of this issue.\n')
                return

            # Create new issue
            createIssue = """
                mutation createIssue($input: CreateIssueInput!) {
                    createIssue(input: $input) {
                        issue {
                            id
                        }
                    }
                }
            """

            variables = {
                "input": {
                    "repositoryId": repoId,
                    "title": errorTitle,
                    "body": errorMessage,
                    "labelIds": [bugLabel, autoLabel]
                }
            }

            result = await cls._executeQuery_async(session, handler, createIssue, variables)
            print('\nThis error has been reported to the Tree Growth team.\n')

            if addToProject:
                issueId = result['data']['createIssue']['issue']['id']
                await cls._addIssueToProject_async(session, handler, issueId, "Tree Growth Projects")

    @staticmethod
    async def _executeQuery_async(session: aiohttp.ClientSession, handler: BugHandler, query: str, variables: dict) -> dict:
        """Sends a GraphQL request to GitHub, retrying connection errors, timeouts, and 5xx/429 responses.

        Args:
            session (aiohttp.ClientSession): the session to send the request with
            handler (BugHandler): the object of reporting details
            query (str): the GraphQL query or mutation
            variables (dict): the variables for the query

        Returns:
            dict: the JSON response

        Raises:
            GithubApiError: if the response contains GraphQL errors
        """
        headers = {"Authorization": f"Bearer {handler.githubKey}"}
        requestBody = {"query": query, "variables": variables}

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                async with session.post(GITHUB_GRAPHQL_URL, json=requestBody, headers=headers) as response:
                    if response.status < 500 and response.status != 429:
                        response.raise_for_status()
                        result = await response.json()
                        if result.get("errors"):
                            raise GithubApiError(result["errors"])
                        return result
                    error = aiohttp.ClientResponseError(response.request_info, response.history, status=response.status, message=response.reason)
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
                error = e

            if attempt == MAX_ATTEMPTS:
                raise error
            await asyncio.sleep(RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1))

    @classmethod
    async def _addIssueToProject_async(cls, session: aiohttp.ClientSession, handler: BugHandler, issueId: str, projectName: str) -> None:
        """Adds an issue to one of the repository's projects.

        Args:
            session (aiohttp.ClientSession): the session to send requests with
            handler (BugHandler): the object of reporting details
            issueId (str): the ID of the issue to add
            projectName (str): the title of the project
        """
        addToProject = """
            mutation addToProject($projectId: ID!, $contentId: ID!) {
                addProjectV2ItemById(input: {projectId: $projectId, contentId: $contentId}) {
                    item {
                        id
                    }
                }
            }
        """

        projectId = await cls._getProjectId_async(session, handler, projectName)
        variables = {
            "projectId": projectId,
            "contentId": issueId
        }
        await cls._executeQuery_async(session, handler, addToProject, variables)

    @classmethod
    async def _getProjectId_async(cls, session: aiohttp.ClientSession, handler: BugHandler, projectName: str) -> str:
        """Gets the ID of one of the repository's projects.

        Args:
            session (aiohttp.ClientSession): the session to send requests with
            handler (BugHandler): the object of reporting details
            projectName (str): the title of the project

        Returns:
            str: the project ID
        """
        # Define the GraphQL query to list projects for the repository
        query = """
            query getProjectId($owner: String!, $repo: String!) {
                repository(owner: $owner, name: $repo) {
                    projectsV2(first: 10) {
                        nodes {
                            id
                            title
                        }
                    }
                }
            }
        """

        variables = {
            "owner": handler.orgName,
            "repo": handler.repoName
        }

        response = await cls._executeQuery_async(session, handler, query, variables)
        projects = response["data"]["repository"]["projectsV2"]["nodes"]

        # Find the project with the matching name and return its ID
        for project in projects:
            if project["title"] == projectName:
                return project["id"]

        raise ValueError(f"Project '{projectName}' not found in repository '{handler.repoName}'.")

    @classmethod
    async def _checkIfIssueExists_async(cls, session: aiohttp.ClientSession, handler: BugHandler, errorTitle: str) -> bool:
        """Checks if an open auto generated issue with the same title already exists in the repository.

        Args:
            session (aiohttp.ClientSession): the session to send requests with
            handler (BugHandler): the object of reporting details
            errorTitle (str): the title of the error

        Returns:
            bool: True if the issue exists, False if it does not
        """
        # Query to return all open issues with auto gen label, one page at a time
        findIssue = """
            query findIssue($owner: String!, $name: String!, $labels: [String!], $after: String) {
                repository(owner: $owner, name: $name) {
                    issues(labels: $labels, first: 100, after: $after, states: [OPEN]) {
                        nodes {
                            title
                        }
                        pageInfo {
                            hasNextPage
                            endCursor
                        }
                    }
                }
            }
        """

        variables = {
            "owner": handler.orgName,
            "name": handler.repoName,
            "labels": [AUTO_LABEL_NAME],
            "after": None,
        }

        while True:
            result = await cls._executeQuery_async(session, handler, findIssue, variables)
            issues = result['data']['repository']['issues']

            if any(node['title'] == errorTitle for node in issues['nodes']):
                return True
            if not issues['pageInfo']['hasNextPage']:
                return False
            variables["after"] = issues['pageInfo']['endCursor']

    @classmethod
    async def _getRepoId_async(cls, session: aiohttp.ClientSession, handler: BugHandler) -> str:
        """Gets the repository ID.

        Args:
            session (aiohttp.ClientSession): the session to send requests with
            handler (BugHandler): the object of reporting details

        Returns:
            str: the repository ID
        """
        # query variables
        getID = """
            query getID($owner: String!, $name: String!) {
                repository(owner: $owner, name: $name) {
                    id
                }
            }
        """

        variables = {
            "owner": handler.orgName,
            "name": handler.repoName
        }

        repoID = await cls._executeQuery_async(session, handler, getID, variables)
        return repoID['data']['repository']['id']

    @classmethod
    async def _get_or_create_label_id_async(cls, session: aiohttp.ClientSession, handler: BugHandler, repo_id: str, label_name: str, color: str = "ededed") -> str:
        """Gets a label ID from the repository, creating it if it does not exist.

        Args:
            session (aiohttp.ClientSession): the session to send requests with
            handler (BugHandler): the object of reporting details
            repo_id (str): the repository ID
            label_name (str): the name of the label
            color (str): the hex color code for creating the label

        Returns:
            str: the label ID
        """
        getLabelQuery = """
            query getLabel($owner: String!, $name: String!, $labelName: String!) {
                repository(owner: $owner, name: $name) {
                    label(name: $labelName) {
                        id
                    }
                }
            }
        """

        variables = {
            "owner": handler.orgName,
            "name": handler.repoName,
            "labelName": label_name
        }

        result = await cls._executeQuery_async(session, handler, getLabelQuery, variables)
        labelData = result.get("data", {}).get("repository", {}).get("label")
        if labelData and labelData.get("id"):
            return labelData["id"]

        createLabelMutation = """
            mutation createLabel($input: CreateLabelInput!) {
                createLabel(input: $input) {
                    label {
                        id
                    }
                }
            }
        """

        createVariables = {
            "input": {
                "repositoryId": repo_id,
                "name": label_name,
                "color": color
            }
        }

        createResult = await cls._executeQuery_async(session, handler, createLabelMutation, createVariables)
        return createResult["data"]["createLabel"]["label"]["id"]
